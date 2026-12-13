// harness/runtime/windows_node_stdio.cjs
// Purpose: Lets Node start a program with piped input and output inside Haskap's Windows jail
//   (an AppContainer, harness.runtime.windows_jail). Node's libuv makes a child's stdio pipes
//   as named pipes "\\?\pipe\uv\<n>", and an AppContainer may create a named pipe only under
//   its own "\\.\pipe\LOCAL\": every other name is refused (ERROR_ACCESS_DENIED), and libuv
//   takes that refusal for a name already in use and tries the next name, without end. So the
//   first spawn with a pipe (a hook, an MCP server, a tool's shell) never returns and the whole
//   program stops. Here each such pipe is made under "\\.\pipe\LOCAL\" instead: a server end
//   this process reads and writes as a stream, and a plain client handle the child inherits
//   (as an fd entry of ``stdio``, which libuv passes on as it is). A pipe past the first three
//   (fd 3 and on: Chrome's DevTools pipe, --remote-debugging-pipe, takes commands on fd 3 and
//   answers on fd 4) carries both ways, as Node's own does.
// Used by: every Node program the Windows jail starts (windows_jail.WinJail.rewrite_env puts
//   it in NODE_OPTIONS as a --require), and tests/native_runtime/test_windows_node_stdio.py.
//
// Covered: spawn, exec, execFile (all through ChildProcess.prototype.spawn), spawnSync,
// execSync and execFileSync (through files in the temporary folder: a synchronous call cannot
// serve a pipe while it waits). Not covered: fork's IPC channel, which libuv makes the same way.
'use strict';

if (process.platform === 'win32') {
  const cp = require('child_process');
  const fs = require('fs');
  const net = require('net');
  const os = require('os');
  const path = require('path');
  const { Duplex, PassThrough } = require('stream');

  let seq = 0;
  const pipeName = () => `\\\\.\\pipe\\LOCAL\\haskap-node-${process.pid}-${++seq}-${Date.now()}`;

  // stdio as an array of at least three entries, each 'pipe' where Node would make a pipe.
  const stdioOf = (stdio) => {
    let out;
    if (typeof stdio === 'string') out = [stdio, stdio, stdio];
    else if (Array.isArray(stdio)) out = stdio.slice();
    else out = [];
    while (out.length < 3) out.push(undefined);
    return out.map((s, i) => (s === 'overlapped' || ((s === undefined || s === null) && i < 3)
      ? 'pipe' : s));
  };

  // One pipe under LOCAL\: its listening server end and an fd of its client end, connected.
  const localPipe = () => {
    const name = pipeName();
    const server = net.createServer();
    server.listen(name);   // bound synchronously: its first instance exists from here
    const fd = fs.openSync(name, 'r+');
    return { server, fd };
  };

  // A two-way stream for a pipe past the first three, usable before its child connects: what
  // is written waits in ``out`` until then, and what the child sends comes through ``in``.
  const lateDuplex = () => {
    const inbound = new PassThrough();
    const out = new PassThrough();
    const stream = new Duplex({
      write(chunk, encoding, done) { out.write(chunk, encoding, done); },
      final(done) { out.end(); done(); },
      read() { inbound.resume(); },
    });
    inbound.on('data', (chunk) => { if (!stream.push(chunk)) inbound.pause(); });
    inbound.on('end', () => stream.push(null));
    return { stream, inbound, out };
  };

  const origSpawn = cp.ChildProcess.prototype.spawn;
  cp.ChildProcess.prototype.spawn = function spawn(options) {
    if (!options || typeof options !== 'object') return origSpawn.call(this, options);
    const stdio = stdioOf(options.stdio);
    if (stdio.includes('ipc') || !stdio.includes('pipe')) return origSpawn.call(this, options);
    const made = [];
    let result;
    try {
      stdio.forEach((s, i) => {
        if (s !== 'pipe') return;
        const p = localPipe();
        made.push({ i, ...p });
        stdio[i] = p.fd;
      });
      result = origSpawn.call(this, { ...options, stdio });
    } catch (error) {
      for (const m of made) m.server.close();
      throw error;
    } finally {
      for (const m of made) fs.closeSync(m.fd);
    }
    const child = this;
    if (!Array.isArray(child.stdio)) child.stdio = [];
    const readers = [];
    for (const m of made) {
      if (m.i > 2) {
        const both = lateDuplex();
        m.server.once('connection', (sock) => {
          m.server.close();
          both.out.pipe(sock);
          sock.pipe(both.inbound);
          sock.on('error', () => both.inbound.end());
          sock.on('close', () => { both.inbound.end(); both.stream.destroy(); });
        });
        child.stdio[m.i] = both.stream;
        readers.push(both.stream);
        continue;
      }
      const stream = new PassThrough();
      m.server.once('connection', (sock) => {
        m.server.close();
        if (m.i === 0) {
          // A named pipe has no half-close: the child reads to its end only once this end is
          // closed, so ending input closes it.
          stream.pipe(sock);
          sock.on('finish', () => sock.destroy());
          sock.on('error', () => stream.destroy());
        } else {
          sock.pipe(stream);
          sock.on('error', () => stream.end());
        }
        stream.on('close', () => sock.destroy());
      });
      child.stdio[m.i] = stream;
      if (m.i === 0) child.stdin = stream;
      else {
        if (m.i === 1) child.stdout = stream;
        if (m.i === 2) child.stderr = stream;
        readers.push(stream);
      }
    }
    if (result !== 0 && result !== undefined) {
      for (const m of made) m.server.close();
      return result;
    }
    // 'close' comes once the program has ended and its output has been read to the end, as
    // for Node's own pipes (each counted as one more close to wait for).
    for (const stream of readers) {
      child._closesNeeded += 1;
      stream.on('close', () => {
        child._closesGot += 1;
        if (child._closesGot === child._closesNeeded) {
          child.emit('close', child.exitCode, child.signalCode);
        }
      });
    }
    child.once('exit', () => {
      // Output nobody reads is drained, as Node does for its own pipes, so 'close' comes.
      process.nextTick(() => {
        for (const stream of readers) {
          if (stream.readableFlowing === null && stream.listenerCount('data') === 0
              && stream.listenerCount('readable') === 0) stream.resume();
        }
      });
    });
    return result;
  };

  const origSpawnSync = cp.spawnSync;
  const spawnSync = (file, args, options) => {
    if (!Array.isArray(args)) { options = args; args = []; }
    options = { ...(options || {}) };
    const stdio = stdioOf(options.stdio);
    if (stdio.includes('ipc') || !stdio.slice(0, 3).includes('pipe')) {
      return origSpawnSync(file, args, options);
    }
    const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'haskap-sync-'));
    const fds = [];
    const outs = {};
    try {
      for (let i = 0; i < 3; i += 1) {
        if (stdio[i] !== 'pipe') continue;
        const p = path.join(tmp, String(i));
        if (i === 0) fs.writeFileSync(p, options.input === undefined ? '' : options.input);
        else outs[i] = p;
        const fd = fs.openSync(p, i === 0 ? 'r' : 'w');
        fds.push(fd);
        stdio[i] = fd;
      }
      for (let i = 3; i < stdio.length; i += 1) if (stdio[i] === 'pipe') stdio[i] = 'ignore';
      delete options.input;
      const ret = origSpawnSync(file, args, { ...options, stdio });
      while (fds.length) fs.closeSync(fds.pop());
      const enc = options.encoding && options.encoding !== 'buffer' ? options.encoding : null;
      ret.output = [null, null, null];
      for (const i of [1, 2]) {
        if (!outs[i]) continue;
        const data = fs.readFileSync(outs[i]);
        ret.output[i] = enc ? data.toString(enc) : data;
      }
      ret.stdout = ret.output[1];
      ret.stderr = ret.output[2];
      return ret;
    } finally {
      while (fds.length) fs.closeSync(fds.pop());
      fs.rmSync(tmp, { recursive: true, force: true });
    }
  };

  // As Node's own checkExecSyncError.
  const failed = (ret, shown) => {
    if (ret.error) return Object.assign(ret.error, ret);
    if (ret.status !== 0) {
      let msg = `Command failed: ${shown}`;
      if (ret.stderr && ret.stderr.length > 0) msg += `\n${ret.stderr.toString()}`;
      return Object.assign(new Error(msg), ret);
    }
    return undefined;
  };

  const execFileSync = (file, args, options) => {
    if (!Array.isArray(args)) { options = args; args = []; }
    options = { ...(options || {}) };
    const inheritStderr = !options.stdio;
    const ret = spawnSync(file, args, options);
    if (inheritStderr && ret.stderr) process.stderr.write(ret.stderr);
    const err = failed(ret, [file, ...args].join(' '));
    if (err) throw err;
    return ret.stdout;
  };

  const execSync = (command, options) => {
    options = { ...(options || {}) };
    const inheritStderr = !options.stdio;
    const ret = spawnSync(command, [], {
      ...options, shell: typeof options.shell === 'string' ? options.shell : true });
    if (inheritStderr && ret.stderr) process.stderr.write(ret.stderr);
    const err = failed(ret, command);
    if (err) throw err;
    return ret.stdout;
  };

  cp.spawnSync = spawnSync;
  cp.execFileSync = execFileSync;
  cp.execSync = execSync;
  // So an ES module's ``import { spawnSync } from "node:child_process"`` gets these too.
  require('module').syncBuiltinESMExports();
}

// adapters/gstack_adapter/shim/live-view.ts: gstack's live view, copied into its installation at
// install (bin/live-view.ts) and started by bin/chrome beside a Chrome that is not headless-only
// (gstack's headed browser, its sidebar extension's): a page on this jail's loopback (argv[2],
// 7690) that the person opens from the run's page as its preview, showing the browser's current
// tab as it changes (DevTools' screencast, from Chrome's DevTools on loopback port argv[3]) and
// passing the person's clicks, scrolling and typing to it. Only one runs (a second exits when
// the port is taken); it stops when Chrome does. Bun's own server and WebSocket; nothing else.
const [port, cdpPort] = [Number(Bun.argv[2] || 7690), Number(Bun.argv[3] || 9222)];

const PAGE = `<!doctype html><meta charset="utf-8"><title>gstack browser</title>
<style>body{margin:0;background:#222}img{display:block;max-width:100%;cursor:default}</style>
<img id="v" tabindex="0" alt="The browser's current page"><script>
const v=document.getElementById('v');const ws=new WebSocket('ws://'+location.host+'/ws');
ws.onmessage=e=>{v.src='data:image/jpeg;base64,'+e.data};
const at=e=>{const r=v.getBoundingClientRect();return{x:(e.clientX-r.left)*v.naturalWidth/r.width,
y:(e.clientY-r.top)*v.naturalHeight/r.height}};
const send=o=>ws.readyState===1&&ws.send(JSON.stringify(o));
for(const t of['mousedown','mouseup','mousemove'])v.addEventListener(t,e=>{e.preventDefault();
send({mouse:t,...at(e),button:['left','middle','right'][e.button]||'left'})});
v.addEventListener('wheel',e=>{e.preventDefault();send({wheel:1,...at(e),dx:e.deltaX,dy:e.deltaY})});
v.addEventListener('keydown',e=>{e.preventDefault();send({key:'keyDown',k:e.key,code:e.code,
text:e.key.length===1?e.key:''})});
v.addEventListener('keyup',e=>{e.preventDefault();send({key:'keyUp',k:e.key,code:e.code})});
v.focus();</script>`;

let cdp: WebSocket | null = null;
let id = 0;
const viewers = new Set<any>();

// The ids of the screenshots asked for: a page that does not change paints no screencast frame,
// so a viewer that joins, and the screencast's start, are sent one still first.
const stills = new Set<number>();

function call(method: string, params: object = {}) {
  if (cdp?.readyState === WebSocket.OPEN) cdp.send(JSON.stringify({ id: ++id, method, params }));
  return id;
}

function still() {
  stills.add(call("Page.captureScreenshot", { format: "jpeg", quality: 70 }));
}

async function attach() {
  // The browser's current page: the first page target DevTools lists.
  let targets: any[] = [];
  try {
    targets = await (await fetch(`http://127.0.0.1:${cdpPort}/json`)).json();
  } catch {
    return false;
  }
  const page = Array.isArray(targets)
    ? targets.find((t) => t && t.type === "page" && t.webSocketDebuggerUrl) : undefined;
  if (!page) return false;
  cdp?.close();
  cdp = new WebSocket(page.webSocketDebuggerUrl);
  cdp.onopen = () => {
    call("Page.startScreencast", { format: "jpeg", quality: 70 });
    still();
  };
  cdp.onmessage = (e) => {
    const m = JSON.parse(String(e.data));
    if (stills.delete(m.id) && m.result?.data) {
      for (const v of viewers) v.send(m.result.data);
    } else if (m.method === "Page.screencastFrame") {
      call("Page.screencastFrameAck", { sessionId: m.params.sessionId });
      for (const v of viewers) v.send(m.params.data);
    }
  };
  cdp.onclose = () => { cdp = null; };
  return true;
}

function input(o: any) {
  if (o.mouse) {
    const type = { mousedown: "mousePressed", mouseup: "mouseReleased", mousemove: "mouseMoved" }[
      o.mouse as string];
    call("Input.dispatchMouseEvent", { type, x: o.x, y: o.y, button: o.mouse === "mousemove"
      ? "none" : o.button, clickCount: o.mouse === "mousemove" ? 0 : 1 });
  } else if (o.wheel) {
    call("Input.dispatchMouseEvent", { type: "mouseWheel", x: o.x, y: o.y, deltaX: o.dx,
      deltaY: o.dy });
  } else if (o.key) {
    call("Input.dispatchKeyEvent", { type: o.key, key: o.k, code: o.code,
      ...(o.text ? { text: o.text } : {}) });
  }
}

try {
  Bun.serve({
    hostname: "127.0.0.1",
    port,
    fetch(req, server) {
      const url = new URL(req.url);
      if (url.pathname === "/ws") return server.upgrade(req) ? undefined
        : new Response("", { status: 400 });
      return new Response(PAGE, { headers: { "content-type": "text/html; charset=utf-8" } });
    },
    websocket: {
      open(ws) { viewers.add(ws); still(); },
      close(ws) { viewers.delete(ws); },
      message(_ws, msg) { try { input(JSON.parse(String(msg))); } catch { /* not ours */ } },
    },
  });
} catch {
  process.exit(0); // another live view already serves this run
}

// Follows the current page (a new tab, a closed one) and stops once Chrome is gone.
let misses = 0;
setInterval(async () => {
  if (!cdp && !(await attach().catch(() => false))) {
    if (++misses > 60) process.exit(0);
  } else {
    misses = 0;
  }
}, 1000);

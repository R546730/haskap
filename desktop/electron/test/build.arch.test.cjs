'use strict';
// Windows/Linux packages ship for x64 and arm64 with the same targets; macOS is unchanged.
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const {options,builderFlags,windowsBuildConfig,releaseFlags}=require('../build.cjs');const pkg=require('../package.json');
test('notarization is requested only for a macOS release build with the flag set',()=>{
  assert.deepEqual(releaseFlags('macos',{}),[]);
  assert.deepEqual(releaseFlags('macos',{HASKAP_NOTARIZE:'0'}),[]);
  assert.deepEqual(releaseFlags('linux',{HASKAP_NOTARIZE:'1'}),[]);
  assert.deepEqual(releaseFlags('windows',{HASKAP_NOTARIZE:'1'}),[]);
  assert.deepEqual(releaseFlags('macos',{HASKAP_NOTARIZE:'1'}),['--config.mac.notarize=true']);
});
test('Windows/Linux targets leave the architecture to the per-runner flag; macOS keeps its targets',()=>{
  // A config arch list would make every runner build every architecture (cross-built).
  // Windows packaging lives in desktop/windows/installer.json; the merged config carries it.
  assert.deepEqual(windowsBuildConfig().win.target,['nsis']);
  assert.equal(windowsBuildConfig().nsis.perMachine,false);
  assert.equal(windowsBuildConfig().nsis.packElevateHelper,false,'per-user app does not ship an untracked elevation helper');
  assert.deepEqual(pkg.build.linux.target,['AppImage','deb']);
  assert.equal(pkg.desktopName,'Haskap.desktop');
  assert.equal(pkg.build.linux.syncDesktopName,true);
  assert.equal(pkg.build.linux.desktop.entry.StartupWMClass,'Haskap');
  assert.deepEqual(pkg.build.mac.target,['dmg','zip']);
  assert(pkg.build.artifactName.includes('${arch}'),'artifact names must differ per architecture');
});
test('packaging flags follow the requested architecture and default to the host',()=>{
  assert.deepEqual(builderFlags('linux','linux','arm64'),['--linux','--arm64']);
  assert.deepEqual(builderFlags('windows','win32','arm64'),['--win','--arm64']);
  assert.deepEqual(builderFlags('windows','win32','x64'),['--win','--x64']);
  assert.deepEqual(builderFlags('linux','linux','x64'),['--linux','--x64']);
  assert.deepEqual(options(['linux'],'linux','arm64'),{target:'linux',arch:'arm64'});
  assert.deepEqual(options(['windows'],'win32','x64'),{target:'windows',arch:'x64'});
  // Its native programs are compiled for the computer building it, so another architecture's
  // Linux package is refused instead of carrying programs that cannot run there.
  assert.deepEqual(options(['linux','arm64'],'linux','arm64'),{target:'linux',arch:'arm64'});
  assert.throws(()=>options(['linux','x64'],'linux','arm64'),/build the x64 Linux package on an x64 computer/);
  assert.throws(()=>options(['linux','arm64'],'linux','x64'),/build the arm64 Linux package on an arm64 computer/);
  assert.equal(options(['linux'],'linux','ia32').arch,'x64');
  assert.throws(()=>options(['linux','ia32'],'linux','x64'),/x64 or arm64/);
  assert.throws(()=>options(['macos','arm64'],'darwin','arm64'),/macOS/);
  assert.throws(()=>options(['windows','arm64'],'linux','arm64'),/target OS/);
});
test('CI builds Windows and Linux on native x64 and arm64 runners; macOS job unchanged',()=>{
  const yaml=require('js-yaml');const workflow=yaml.load(fs.readFileSync(path.join(__dirname,'../../../.github/workflows/desktop-build.yml'),'utf8'));
  const include=workflow.jobs.desktop.strategy.matrix.include;
  const key=e=>e.target+'/'+(e.arch||'');
  assert.deepEqual(include.map(key).sort(),['linux/arm64','linux/x64','macos/','windows/arm64','windows/x64']);
  const runner=Object.fromEntries(include.map(e=>[key(e),e.runner]));
  assert.equal(runner['macos/'],'macos-latest');
  assert.match(runner['linux/arm64'],/arm/);assert.match(runner['windows/arm64'],/arm/);
  assert.doesNotMatch(runner['linux/x64'],/arm/);assert.doesNotMatch(runner['windows/x64'],/arm/);
  const dist=workflow.jobs.desktop.steps.find(s=>String(s.run||'').startsWith('npm run dist:'));
  assert.equal(dist.run,'npm run dist:${{ matrix.target }} -- ${{ matrix.arch }}');
});
test('both desktop workflows make the brand .venv before testing or packaging',()=>{
  // build.cjs brandPython() throws without <root>/.venv/bin/python, which a clean
  // runner lacks: desktop-release.yml once had no step making it, so every
  // release job died in brandIcons(). One composite action, used by both, so
  // the step cannot drift between the workflows again.
  const yaml=require('js-yaml');
  const load=p=>yaml.load(fs.readFileSync(path.join(__dirname,'../../../',p),'utf8'));
  const action=load('.github/actions/brand-venv/action.yml');
  assert.equal(action.runs.using,'composite');
  const script=action.runs.steps.map(s=>s.run||'').join('\n');
  for(const needle of ['python -m venv .venv','resvg-py','pillow','requirements.lock',
                       '--require-hashes','import resvg_py, PIL'])
    assert(script.includes(needle),'brand-venv action is missing: '+needle);
  for(const [file,job] of [['.github/workflows/desktop-build.yml','desktop'],
                           ['.github/workflows/desktop-release.yml','release']]){
    const steps=load(file).jobs[job].steps;
    const brand=steps.findIndex(s=>s.uses==='./.github/actions/brand-venv');
    assert(brand>=0,file+' does not use the brand-venv action');
    const at=prefix=>steps.findIndex(s=>String(s.run||'').startsWith(prefix));
    assert(brand<at('npm test')&&brand<at('npm run dist:'),file+' makes .venv too late');
  }
});
test('release secrets reach only the macOS dist step',()=>{
  const yaml=require('js-yaml');
  const workflow=yaml.load(fs.readFileSync(path.join(__dirname,'../../../.github/workflows/desktop-release.yml'),'utf8'));
  const job=workflow.jobs.release;
  assert.equal(job.env,undefined,'secrets must not sit in job-level env');
  const dist=job.steps.find(s=>String(s.run||'').startsWith('npm run dist:'));
  for(const name of ['CSC_LINK','CSC_KEYCHAIN_PASSWORD','APPLE_ID',
                     'APPLE_APP_SPECIFIC_PASSWORD','APPLE_TEAM_ID','HASKAP_NOTARIZE',
                     'CSC_IDENTITY_AUTO_DISCOVERY']){
    assert(name in dist.env,'dist step is missing '+name);
    assert(String(dist.env[name]).includes("matrix.target == 'macos'"),
           name+' is not gated to the macOS job');
  }
  for(const step of job.steps){
    if(step===dist)continue;
    assert(!JSON.stringify(step).includes('secrets.'),
           'a secret reaches a step other than dist: '+JSON.stringify(step).slice(0,120));
  }
});
test('desktop builds cancel superseded runs and every job has a timeout',()=>{
  const yaml=require('js-yaml');
  const load=p=>yaml.load(fs.readFileSync(path.join(__dirname,'../../../',p),'utf8'));
  const build=load('.github/workflows/desktop-build.yml');
  assert.equal(build.concurrency['cancel-in-progress'],true);
  assert.match(build.concurrency.group,/desktop-build-.*github\.ref/);
  for(const [file,jobs] of [['.github/workflows/desktop-build.yml',build.jobs],
                            ['.github/workflows/desktop-release.yml',
                             load('.github/workflows/desktop-release.yml').jobs]])
    for(const [name,job] of Object.entries(jobs))
      assert.equal(job['timeout-minutes'],60,file+' job '+name+' has no 60-minute timeout');
});

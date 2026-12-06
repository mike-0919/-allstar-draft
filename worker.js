/* The Python interpreter and all draft decisions run in this dedicated worker. */
let py, started=false;
let queue = Promise.resolve();
const runtimeURL = 'https://cdn.jsdelivr.net/pyodide/v0.27.7/full/';
async function start() {
  importScripts(runtimeURL + 'pyodide.js');
  py = await loadPyodide({indexURL: runtimeURL});
  const files = ['save_migration.py', 'aptitude_migrations.json', 'valuation.py', 'draft_manager.py', 'web_engine.py', 'management.py', 'lineup.py', 'allstar_2026_improved_database_v3.json', 'browser_check.py', 'feature_checks.py'];
  await Promise.all(files.map(async name => {
    const res = await fetch(new URL(name+'?v=save-recovery-20261206', self.location.href),{cache:'no-cache'});
    if (!res.ok) throw new Error(name + ' の読み込みに失敗しました (' + res.status + ')');
    py.FS.writeFile(name, new Uint8Array(await res.arrayBuffer()));
  }));
  await py.runPythonAsync('from web_engine import dispatch\nimport json');
  started=true;
}
self.onmessage = ({data}) => {
  queue = queue.then(async () => {
    try {
      if (!started) await start();
      if(data.request.op === 'selftest') {
        const result = JSON.parse(await py.runPythonAsync('import json\nfrom feature_checks import run_feature_checks\njson.dumps(run_feature_checks(3))'));
        self.postMessage({id:data.id,result});
        return;
      }
      py.globals.set('request_json', JSON.stringify(data.request));
      const result = JSON.parse(await py.runPythonAsync('dispatch(json.loads(request_json))'));
      self.postMessage({id:data.id, result});
    } catch (e) { self.postMessage({id:data.id, error:String(e.message || e)}); }
  });
};

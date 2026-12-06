document.getElementById('run').onclick=()=>{
 const button=document.getElementById('run'),status=document.getElementById('status'),out=document.getElementById('result');
 button.disabled=true;status.textContent='Pythonを読み込み、配置変更・DB管理・打順・126人ドラフトを3回検証中…';out.textContent='';
 const worker=new Worker('worker.js?v=save-recovery-20261206'),start=performance.now();
 worker.onmessage=({data})=>{button.disabled=false;if(data.error){status.textContent='検証に失敗しました';out.textContent=data.error;}else{status.textContent='全検査に合格しました';out.textContent=JSON.stringify({...data.result,startup_and_tests_seconds:Math.round((performance.now()-start)/100)/10,userAgent:navigator.userAgent},null,2);}worker.terminate();};
 worker.onerror=e=>{status.textContent='読み込みに失敗しました';out.textContent=e.message;button.disabled=false;worker.terminate();};
 worker.postMessage({id:1,request:{op:'selftest'}});
};

const $=s=>document.querySelector(s), all=s=>[...document.querySelectorAll(s)];
const tabs=all('.switch a'), rows=all('details'), modal=$('dialog');
const labels=[
 'Windows Copy theme with live throughput graph and extended controls',
 'Dark transfer queue with tabs, progress bars, and pending files',
 'Built-in FTP and FTPS transfers with saved encrypted profiles',
 'Windows-style file conflict dialog with replace, rename, skip, and resume',
 'Five visual themes with custom accents and theme-matched toggles',
 'Arabic interface with full right-to-left (RTL) controls'
];
for(let i=0;i<54;i++){
 const t=i/53, path=document.createElementNS('http://www.w3.org/2000/svg','path');
 path.setAttribute('d',`M-20 ${125+320*t} C210 ${120+400*t} 305 ${695-360*t} 725 365 S1220 ${70+565*t} 1520 ${50+275*t}`);
 path.setAttribute('opacity',.32+.55*Math.sin(Math.PI*t));
 $('.wave g').append(path);
}
function update(link,i){
 link.href=tabs[i].href;
 const img=link.querySelector('img');
 img.src=link.href;img.alt=labels[i];
}
tabs.forEach((tab,i)=>{
 tab.setAttribute('role','button');
 tab.setAttribute('aria-pressed',String(!i));
 tab.onkeydown=e=>{if(e.key===' '){e.preventDefault();tab.click()}};
 tab.onclick=e=>{
  e.preventDefault();
  tabs.forEach(a=>a.setAttribute('aria-pressed',String(a===tab)));
  update($('figure a'),i);
  $('figcaption').textContent='FlashCopier 1.2 · '+labels[i];
 };
});
rows.forEach((row,i)=>row.querySelector('summary').onclick=e=>{
 e.preventDefault();
 rows.forEach(r=>r.open=r===row);
 update($('.detail'),i);
});
all('.shot').forEach(link=>link.onclick=e=>{
 if(!modal.showModal)return;
 e.preventDefault();
 $('dialog img').src=link.href;
 $('dialog img').alt=link.querySelector('img').alt;
 modal.showModal();
});
modal.onclick=e=>{if(e.target!==$('dialog img'))modal.close()};

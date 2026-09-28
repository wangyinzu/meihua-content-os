'use strict';
window.meihuaDownload={zipStored(files){
 const encoder=new TextEncoder(),table=Uint32Array.from({length:256},(_,n)=>{let c=n;for(let i=0;i<8;i++)c=c&1?0xedb88320^(c>>>1):c>>>1;return c>>>0;});
 const u16=(v,o,n)=>v.setUint16(o,n,true),u32=(v,o,n)=>v.setUint32(o,n>>>0,true),locals=[],central=[];let offset=0;
 for(const file of files){
  const name=encoder.encode(file.name),bytes=file.bytes,crc=(bytes.reduce((c,b)=>table[(c^b)&255]^(c>>>8),0xffffffff)^0xffffffff)>>>0;
  const local=new Uint8Array(30+name.length),lv=new DataView(local.buffer);u32(lv,0,0x04034b50);u16(lv,4,20);u16(lv,6,0x800);u16(lv,8,0);u16(lv,10,0);u16(lv,12,0x21);u32(lv,14,crc);u32(lv,18,bytes.length);u32(lv,22,bytes.length);u16(lv,26,name.length);u16(lv,28,0);local.set(name,30);locals.push(local,bytes);
  const dir=new Uint8Array(46+name.length),dv=new DataView(dir.buffer);u32(dv,0,0x02014b50);u16(dv,4,20);u16(dv,6,20);u16(dv,8,0x800);u16(dv,10,0);u16(dv,12,0);u16(dv,14,0x21);u32(dv,16,crc);u32(dv,20,bytes.length);u32(dv,24,bytes.length);u16(dv,28,name.length);u16(dv,30,0);u16(dv,32,0);u16(dv,34,0);u16(dv,36,0);u32(dv,38,0);u32(dv,42,offset);dir.set(name,46);central.push(dir);offset+=local.length+bytes.length;
 }
 const directorySize=central.reduce((n,x)=>n+x.length,0),end=new Uint8Array(22),ev=new DataView(end.buffer);u32(ev,0,0x06054b50);u16(ev,8,files.length);u16(ev,10,files.length);u32(ev,12,directorySize);u32(ev,16,offset);u16(ev,20,0);
 return new Blob([...locals,...central,end],{type:'application/zip'});
}};

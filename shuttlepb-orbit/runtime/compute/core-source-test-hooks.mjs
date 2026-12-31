import {registerHooks} from 'node:module';
import {existsSync} from 'node:fs';
import {fileURLToPath} from 'node:url';
registerHooks({
 resolve(specifier,context,next){
  if(specifier==='@noble/hashes/sha2.js')return {url:'data:text/javascript,'+encodeURIComponent("import {createHash} from 'node:crypto'; export const sha256=b=>new Uint8Array(createHash('sha256').update(b).digest());"),shortCircuit:true};
  if(specifier==='@noble/hashes/utils.js')return {url:'data:text/javascript,'+encodeURIComponent("export const bytesToHex=b=>Buffer.from(b).toString('hex');"),shortCircuit:true};
  if(specifier.startsWith('.')&&specifier.endsWith('.js')&&context.parentURL?.startsWith('file:')){
   const u=new URL(specifier,context.parentURL),p=fileURLToPath(u);
   if(!existsSync(p)&&existsSync(p.replace(/\.js$/,'.ts')))return {url:u.href.replace(/\.js$/,'.ts'),shortCircuit:true};
  }
  return next(specifier,context);
 }
});

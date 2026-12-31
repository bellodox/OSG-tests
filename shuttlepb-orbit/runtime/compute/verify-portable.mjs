#!/usr/bin/env node
// SPDX-License-Identifier: Apache-2.0
// Offline verifier for exactly the same journal format used by native compute.
import { createHash } from 'node:crypto';
import { readFile, stat } from 'node:fs/promises';
import { verifyExactV5 } from '../../packages/core/src/compute-exact-v5.js';
import { createPortableVerifier } from '../../packages/core/src/compute-portable.js';
const [mode,file] = process.argv.slice(2);
try {
  if (!file || !['capabilities','proofs','exact'].includes(mode)) throw new Error('Usage: verify-portable.mjs capabilities|proofs|exact FILE');
  if ((await stat(file)).size > 64*1024*1024) throw new Error('Journal size limit');
  const raw = await readFile(file);
  if (raw.length > 64*1024*1024 || raw.some(b => b > 127)) throw new Error('Journal size/encoding');
  const v = createPortableVerifier(bytes => createHash('sha256').update(bytes).digest('hex'));
  const result = mode==='exact' ? verifyExactV5(raw.toString('ascii'),bytes=>createHash('sha256').update(bytes).digest('hex')) : mode==='capabilities' ? v.verifyPortableJournal(raw.toString('ascii')) : v.verifyProofJournal(raw.toString('ascii'));
  console.log(JSON.stringify({ok:true,format:result.format,head:result.head,counts:result.counts,verification:mode==='capabilities'?'exact_capabilities_and_finite_numeric_samples':'exact_claims'}));
} catch (error) { console.error(`Verification failed: ${error.message}`); process.exitCode=1; }

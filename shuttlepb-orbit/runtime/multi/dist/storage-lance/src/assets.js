// Copyright 2026 Vlad Bellomorski
// SPDX-License-Identifier: Apache-2.0
// Immutable content-addressed files kept inside the store directory, so backup and restore carry them.
import { createHash, randomUUID } from 'node:crypto';
import { lstat, mkdir, readFile, rename, rm, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { OsgError } from '../../contracts/src/index.js';
const missing = () => new OsgError('VERIFY_FAILED', 'Compute asset is missing or altered');
const sha = (text) => createHash('sha256').update(text, 'utf8').digest('hex');
export function openAssets(storeDirectory) {
    const directory = path.join(storeDirectory, 'assets');
    const get = async (id) => {
        if (!/^[0-9a-f]{64}$/.test(id))
            throw missing();
        const file = path.join(directory, id);
        let text;
        try {
            if (!(await lstat(directory)).isDirectory() || !(await lstat(file)).isFile())
                throw missing();
            text = await readFile(file, 'utf8');
        }
        catch {
            throw missing();
        }
        if (sha(text) !== id)
            throw missing();
        return text;
    };
    return {
        get,
        async put(text) {
            const id = sha(text);
            // An intact copy is left alone (Windows may refuse to replace an open file); a damaged one is rewritten.
            if (await get(id).then(() => true, () => false))
                return id;
            await mkdir(directory, { recursive: true });
            if (!(await lstat(directory)).isDirectory())
                throw missing();
            const temporary = path.join(directory, `.${randomUUID()}.tmp`);
            try {
                await writeFile(temporary, text, { flag: 'wx' });
                await rename(temporary, path.join(directory, id));
            }
            finally {
                await rm(temporary, { force: true });
            }
            await get(id);
            return id;
        }
    };
}

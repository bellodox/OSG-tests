// Copyright 2026 Vlad Bellomorski
// SPDX-License-Identifier: Apache-2.0
import * as lance from '@lancedb/lancedb';
import { Field, Int64, List, Schema, Struct, Utf8 } from 'apache-arrow';
import { lstat, mkdir, mkdtemp, rename, rm } from 'node:fs/promises';
import path from 'node:path';
import { OsgError, blankRow } from '../../contracts/src/index.js';
const compactEvery = 25;
const text = new Utf8();
const integer = new Int64();
const list = () => new List(new Field('item', integer, true));
const extent = new Struct([
    new Field('frame_id', text, true), new Field('t', list(), true), new Field('q', list(), true),
    new Field('ext_min', list(), true), new Field('ext_max', list(), true)
]);
const columns = ['row_key', 'row_type', 'element_id', 'kind', 'op', 'supersedes', 'status', 'src', 'dst', 'predicate',
    'valid_from', 'valid_to', 'observed_at', 'extent', 'props', 'source_hash', 'content_hash', 'commit_id', 'branch',
    'parents', 'delta_hash', 'actor', 'generation', 'committed_at', 'source_git_revision', 'head'];
const integerFields = new Set(['valid_from', 'valid_to', 'observed_at', 'generation', 'committed_at']);
const schema = new Schema(columns.map((column) => new Field(column, column === 'extent' ? extent : integerFields.has(column) ? integer : text, column !== 'row_key' && column !== 'row_type')));
// toArray() converts the nested `extent` struct row by row (about 20x slower); read Arrow columns directly instead.
function convert(arrow) {
    if (arrow.numRows === 0)
        return [];
    const vectors = columns.filter((column) => column !== 'extent').map((column) => [column, arrow.getChild(column)]);
    const parts = ['frame_id', 't', 'q', 'ext_min', 'ext_max'].map((name) => arrow.getChild('extent').getChild(name));
    const out = [];
    for (let i = 0; i < arrow.numRows; i++) {
        const row = {};
        for (const [column, vector] of vectors) {
            const value = vector.get(i);
            row[column] = integerFields.has(column) && value != null ? Number(value) : value;
        }
        const frame = parts[0].get(i);
        row.extent = frame == null ? null : {
            frame_id: frame,
            ...Object.fromEntries(['t', 'q', 'ext_min', 'ext_max'].map((name, k) => {
                const value = parts[k + 1].get(i);
                return [name, value ? Array.from(value, Number) : value];
            }))
        };
        out.push(row);
    }
    return out;
}
export async function openStore(directory, create = false) {
    const connection = await lance.connect(directory, { readConsistencyInterval: 0 });
    let table;
    if (create) {
        if (!(await connection.tableNames()).includes('graph')) {
            await mkdir(directory, { recursive: true });
            const staging = await mkdtemp(path.join(directory, '.init-'));
            try {
                const stagedConnection = await lance.connect(staging, { readConsistencyInterval: 0 });
                // Create ROOT as initial data. Publish only the complete local table directory.
                const stagedTable = await stagedConnection.createTable('graph', lance.makeArrowTable([
                    { ...blankRow({ row_key: 'head:main', row_type: 'head', branch: 'main', head: 'ROOT' }),
                        extent: { frame_id: null, t: null, q: null, ext_min: null, ext_max: null } }
                ], { schema }), { mode: 'create' });
                stagedTable.close();
                stagedConnection.close();
                const destination = path.join(directory, 'graph.lance');
                try {
                    await rename(path.join(staging, 'graph.lance'), destination);
                }
                catch (error) {
                    // A nonempty winner cannot be replaced by directory rename; other failures propagate.
                    if (!['EEXIST', 'ENOTEMPTY', 'EPERM'].includes(error.code ?? ''))
                        throw error;
                    const stat = await lstat(destination);
                    if (!stat.isDirectory() || stat.isSymbolicLink())
                        throw error;
                }
            }
            finally {
                await rm(staging, { recursive: true, force: true });
            }
        }
        table = await connection.openTable('graph');
    }
    else {
        if (!(await connection.tableNames()).includes('graph'))
            throw new OsgError('NOT_INITIALIZED', 'Graph is not initialized');
        table = await connection.openTable('graph');
    }
    let cached;
    const heads = await table.query().where("row_key = 'head:main'").toArray();
    if (!heads.length)
        throw new OsgError('NOT_INITIALIZED', 'Graph has no main head; initialization is incomplete. Preserve the store for recovery.');
    if (heads.length !== 1 || heads[0].row_type !== 'head' || heads[0].branch !== 'main' ||
        typeof heads[0].head !== 'string' || !/^(ROOT|c[0-9a-f]{64})$/.test(heads[0].head)) {
        throw new OsgError('VERIFY_FAILED', 'Invalid main head');
    }
    return {
        // toArray() converts the nested `extent` struct row by row (about 20x slower); read Arrow columns directly instead.
        // Table versions are immutable, so rows read at a version can be reused until the version changes.
        async rows() {
            const version = await table.version();
            if (cached && cached.version === version)
                return structuredClone(cached.rows);
            const out = convert(await table.query().toArrow());
            // Do not associate rows fetched across a concurrent publication with the old version.
            cached = (await table.version()) === version ? { version, rows: out } : undefined;
            return structuredClone(out);
        },
        async commitRows() { return convert(await table.query().where("row_type = 'commit'").toArrow()); },
        async commitRow(id) {
            if (!/^c[0-9a-f]{64}$/.test(id))
                throw new OsgError('INVALID_SCHEMA', 'Invalid commit id');
            return convert(await table.query().where(`row_key = 'commit:${id}'`).toArrow())[0] ?? null;
        },
        async rowsOfCommits(ids, kind) {
            const out = [];
            if (ids.some((id) => !/^c[0-9a-f]{64}$/.test(id)))
                throw new OsgError('INVALID_SCHEMA', 'Invalid commit id');
            if (kind !== undefined && !/^[a-z][a-z0-9_]{0,31}$/.test(kind))
                throw new OsgError('INVALID_SCHEMA', 'Invalid kind');
            for (let i = 0; i < ids.length; i += 200) {
                const list = ids.slice(i, i + 200).map((id) => `'${id}'`).join(',');
                out.push(...convert(await table.query().where(`row_type = 'elem' AND commit_id IN (${list})${kind === undefined ? '' : " AND kind = '" + kind + "'"}`).toArrow()));
            }
            return out;
        },
        async rowsOfKind(kind) {
            if (!/^[a-z][a-z0-9_]{0,31}$/.test(kind))
                throw new OsgError('INVALID_SCHEMA', 'Invalid kind');
            return convert(await table.query().where(`row_type = 'elem' AND kind = '${kind}'`).toArrow());
        },
        async rowsOfElement(elementId) {
            return convert(await table.query().where(`row_type = 'elem' AND element_id = '${elementId.replace(/'/g, "''")}'`).toArrow());
        },
        close() { table.close(); connection.close(); },
        async head(branch) {
            const row = (await table.query().where(`row_key = 'head:${branch}'`).toArray())[0];
            return row?.head ?? null;
        },
        async deleteOrphans(ids) {
            if (ids.length > 10000 || ids.some(id => !/^c[0-9a-f]{64}$/.test(id)))
                throw new OsgError('INVALID_SCHEMA', 'Invalid orphan IDs');
            const rows = convert(await table.query().toArrow());
            const commits = new Map(rows.filter(r => r.row_type === 'commit').map(r => [r.commit_id, r]));
            const heads = rows.filter(r => r.row_type === 'head').map(r => r.head);
            const accepted = new Set(), pending = [...heads];
            while (pending.length) {
                const id = pending.pop();
                if (id === 'ROOT' || accepted.has(id))
                    continue;
                const row = commits.get(id);
                if (!row)
                    throw new OsgError('VERIFY_FAILED', 'Missing committed ancestor');
                accepted.add(id);
                pending.push(...JSON.parse(row.parents));
            }
            const cutoff = (Date.now() - 24 * 60 * 60 * 1000) * 1000;
            const eligible = [...new Set(ids)].filter(id => {
                const row = commits.get(id);
                return row !== undefined && !accepted.has(id) && row.committed_at !== null && row.committed_at < cutoff &&
                    !JSON.parse(row.parents).some((p) => heads.includes(p));
            });
            // With append-only HEAD advancement a rejected old parent cannot become
            // current again. Never remove a commit whose parent is a current HEAD.
            let count = 0;
            for (let i = 0; i < eligible.length; i += 200) {
                const batch = eligible.slice(i, i + 200);
                const wanted = new Set(batch);
                await table.delete(`row_type IN ('commit','elem') AND commit_id IN (${batch.map(id => "'" + id + "'").join(',')})`);
                count += rows.filter(r => r.commit_id && wanted.has(r.commit_id) && r.row_type !== 'head').length;
            }
            cached = undefined;
            return count;
        },
        async publish(rows, expectedHead) {
            if (!/^(ROOT|c[0-9a-f]{64})$/.test(expectedHead) || rows.filter((row) => row.row_type === 'head').length !== 1 ||
                rows.filter((row) => row.row_type === 'commit').length !== 1 ||
                rows.some((row) => row.row_type === 'head' && row.row_key !== 'head:main')) {
                throw new OsgError('INVALID_DELTA', 'Invalid head CAS');
            }
            const seen = new Set();
            // Only incoming non-head keys can violate append-only identity. Avoid transferring
            // every historical row key into JS on every small live-world publication.
            const existing = new Set();
            const candidates = [...new Set(rows.filter((row) => row.row_type !== 'head').map((row) => row.row_key))];
            for (let i = 0; i < candidates.length; i += 200) {
                const list = candidates.slice(i, i + 200).map((key) => `'${key.replace(/'/g, "''")}'`).join(',');
                for (const row of await table.query().where(`row_key IN (${list})`).select(['row_key']).toArray())
                    existing.add(row.row_key);
            }
            for (const row of rows) {
                if (seen.has(row.row_key) || (row.row_type !== 'head' && existing.has(row.row_key)))
                    throw new OsgError('INVALID_DELTA', 'Duplicate or mutable row key');
                seen.add(row.row_key);
            }
            cached = undefined; // Never serve a pre-publication view after a failed/ambiguous write.
            const result = await table.mergeInsert('row_key')
                .whenMatchedUpdateAll({ where: `target.head = '${expectedHead}'` }).whenNotMatchedInsertAll().execute(lance.makeArrowTable(rows.map((row) => ({ ...row, extent: row.extent ? {
                    frame_id: row.extent.frame_id, t: row.extent.t?.map(BigInt) ?? null, q: row.extent.q?.map(BigInt) ?? null,
                    ext_min: row.extent.ext_min?.map(BigInt) ?? null, ext_max: row.extent.ext_max?.map(BigInt) ?? null
                } : { frame_id: null, t: null, q: null, ext_min: null, ext_max: null },
                valid_from: row.valid_from == null ? null : BigInt(row.valid_from), valid_to: row.valid_to == null ? null : BigInt(row.valid_to),
                observed_at: row.observed_at == null ? null : BigInt(row.observed_at), generation: row.generation == null ? null : BigInt(row.generation),
                committed_at: row.committed_at == null ? null : BigInt(row.committed_at) })), { schema }));
            const accepted = Number(result.numUpdatedRows) === 1;
            // History lives in rows, not in table versions: merge the per-commit fragments and drop old versions periodically.
            const generation = rows.find((row) => row.row_type === 'commit')?.generation ?? 0;
            if (accepted && generation > 0 && generation % compactEvery === 0) {
                try {
                    await table.optimize({ cleanupOlderThan: new Date(Date.now() - 60_000) });
                }
                catch { /* maintenance is best effort */ }
            }
            return accepted;
        }
    };
}
export * from './assets.js';

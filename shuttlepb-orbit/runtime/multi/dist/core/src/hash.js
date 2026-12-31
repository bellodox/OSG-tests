// Copyright 2026 Vlad Bellomorski
// SPDX-License-Identifier: Apache-2.0
import { sha256 } from '@noble/hashes/sha2.js';
import { bytesToHex } from '@noble/hashes/utils.js';
import { OsgError } from '../../contracts/src/index.js';
// Canonical keys follow JS UTF-16 ordering; null-valued object members are absent.
export function canon(value) {
    if (value == null)
        return 'null';
    if (typeof value === 'string')
        return JSON.stringify(value.normalize('NFC'));
    if (typeof value === 'boolean')
        return String(value);
    if (typeof value === 'number' || typeof value === 'bigint') {
        if ((typeof value === 'number' && !Number.isSafeInteger(value)) ||
            (typeof value === 'bigint' && (value > BigInt(Number.MAX_SAFE_INTEGER) || value < BigInt(Number.MIN_SAFE_INTEGER)))) {
            throw new OsgError('INVALID_SCHEMA', 'Hashed numbers must be safe integers');
        }
        return String(value);
    }
    if (Array.isArray(value) || ArrayBuffer.isView(value)) {
        return `[${Array.from(value, canon).join(',')}]`;
    }
    if (typeof value === 'object') {
        const object = value;
        const entries = Object.keys(object).filter((key) => object[key] != null &&
            !(typeof object[key] === 'object' && !Array.isArray(object[key]) && !ArrayBuffer.isView(object[key]) &&
                Object.values(object[key]).every((entry) => entry == null)));
        if (entries.some((key) => key !== key.normalize('NFC')) || new Set(entries.map((key) => key.normalize('NFC'))).size !== entries.length) {
            throw new OsgError('INVALID_SCHEMA', 'Noncanonical object key');
        }
        return `{${entries.sort().map((key) => `${JSON.stringify(key)}:${canon(object[key])}`).join(',')}}`;
    }
    throw new OsgError('INVALID_SCHEMA', 'Unsupported hashed value');
}
export function hash(value) {
    return bytesToHex(sha256(new TextEncoder().encode(canon(value))));
}
export function contentHash(element) {
    const { element_id, kind, op, status, src, dst, predicate, extent, props, source_hash } = element;
    return hash({ element_id, kind, op, status, src, dst, predicate, extent, props, source_hash });
}
export function escapeComponent(value) {
    return value.normalize('NFC').replace(/[\%#|~@.]/g, (character) => `%${character.charCodeAt(0).toString(16).toUpperCase().padStart(2, '0')}`);
}
export function sourcePath(path) {
    const normalized = path.replace(/\\/g, '/').normalize('NFC');
    if (!normalized || normalized.startsWith('/') || /^[a-z]:/i.test(normalized) || normalized.split('/').some((part) => !part || part === '.' || part === '..')) {
        throw new OsgError('INVALID_SCHEMA', 'Source path must be workspace-relative');
    }
    return normalized.split('/').map((segment) => segment.replace(/[%#|~@]/g, (character) => `%${character.charCodeAt(0).toString(16).toUpperCase()}`)).join('/');
}

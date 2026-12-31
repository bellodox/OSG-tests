// SPDX-License-Identifier: Apache-2.0
// Runtime-neutral helpers for the bounded mathematical verifier. The core
// receives its SHA-256 implementation from the existing hash dependency.
export function assert(condition, message = 'mathematical check failed') { if (!condition)
    throw new Error(message); }
assert.equal = (a, b, message) => assert(a === b, message);
assert.notEqual = (a, b, message) => assert(a !== b, message);
function same(a, b) { if (a === b)
    return true; if (!a || !b || typeof a !== 'object' || typeof b !== 'object' || Array.isArray(a) !== Array.isArray(b))
    return false; const ak = Object.keys(a).sort(), bk = Object.keys(b).sort(); return ak.length === bk.length && ak.every((k, i) => k === bk[i] && same(a[k], b[k])); }
assert.deepEqual = (a, b, message) => assert(same(a, b), message);
export const canon = x => x === null || typeof x !== 'object' ? JSON.stringify(x) : Array.isArray(x) ? `[${x.map(canon).join(',')}]` : `{${Object.keys(x).sort().map(k => JSON.stringify(k) + ':' + canon(x[k])).join(',')}}`;
// Strict RFC 4648 standard base64: no whitespace, aliases or unused tail bits.
export function decodeBase64(s, maxBytes) {
    assert(typeof s === 'string' && s.length % 4 === 0 && s.length <= Math.ceil(maxBytes / 3) * 4, 'base64 size');
    const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
    const pad = s.endsWith('==') ? 2 : s.endsWith('=') ? 1 : 0;
    const len = s.length / 4 * 3 - pad;
    assert(len > 0 && len <= maxBytes, 'base64 size');
    const bytes = new Uint8Array(len);
    let pos = 0;
    for (let i = 0; i < s.length; i += 4) {
        const last = i + 4 === s.length;
        const a = alphabet.indexOf(s[i]), b = alphabet.indexOf(s[i + 1]), c = s[i + 2] === '=' ? -1 : alphabet.indexOf(s[i + 2]), d = s[i + 3] === '=' ? -1 : alphabet.indexOf(s[i + 3]);
        assert(a >= 0 && b >= 0, 'base64 alphabet');
        if (last && pad === 2) {
            assert(s[i + 2] === '=' && s[i + 3] === '=' && (b & 15) === 0, 'base64 tail');
        }
        else if (last && pad === 1) {
            assert(c >= 0 && s[i + 3] === '=' && (c & 3) === 0, 'base64 tail');
        }
        else
            assert(c >= 0 && d >= 0, 'base64 alphabet');
        bytes[pos++] = (a << 2) | (b >> 4);
        if (pos < len)
            bytes[pos++] = (b << 4) | (c >> 2);
        if (pos < len)
            bytes[pos++] = (c << 6) | d;
    }
    return bytes;
}

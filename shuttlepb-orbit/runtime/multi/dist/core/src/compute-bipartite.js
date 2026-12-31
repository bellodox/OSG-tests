// Copyright 2026 Vlad Bellomorski
// SPDX-License-Identifier: Apache-2.0
// Maximum-weight independent set on bipartite conflict graphs: detect a 2-colouring, then take a minimum weighted
// vertex cover from a maximum flow (Dinic). A pure function with no storage access. Its output is not trusted:
// checkCertificate verifies it independently.
import { checkCertificate, CERTIFICATE_VERSION } from './compute-verify.js';
function colour(n, adjacent) {
    const side = new Int8Array(n).fill(-1), parent = new Int32Array(n).fill(-1), depth = new Int32Array(n);
    const queue = [];
    for (let start = 0; start < n; start++) {
        if (side[start] !== -1)
            continue;
        side[start] = 0;
        queue.length = 0;
        queue.push(start);
        for (let i = 0; i < queue.length; i++) {
            const v = queue[i];
            for (const u of adjacent[v]) {
                if (side[u] === -1) {
                    side[u] = 1 - side[v];
                    parent[u] = v;
                    depth[u] = depth[v] + 1;
                    queue.push(u);
                }
                else if (side[u] === side[v]) {
                    const left = [v], right = [u];
                    let a = v, b = u;
                    while (a !== b) {
                        if (depth[a] >= depth[b]) {
                            a = parent[a];
                            left.push(a);
                        }
                        else {
                            b = parent[b];
                            right.push(b);
                        }
                    }
                    right.pop();
                    return { oddCycle: [...left, ...right.reverse()] };
                }
            }
        }
    }
    return { side };
}
/** `problem` uses the MVP form: positive integer weights and strictly sorted edges [a, b] with a < b. */
export function solveBipartite(problem) {
    const { weights, edges } = problem;
    // The empty certificate is only a shape and range check of the problem itself.
    checkCertificate({ version: CERTIFICATE_VERSION, weights, edges, selected: [], flow: [], value: 0 }, true);
    const n = weights.length, m = edges.length;
    const adjacent = Array.from({ length: n }, () => []);
    for (const [a, b] of edges) {
        adjacent[a].push(b);
        adjacent[b].push(a);
    }
    const coloured = colour(n, adjacent);
    if ('oddCycle' in coloured)
        return { applicable: false, oddCycle: coloured.oddCycle };
    const { side } = coloured;
    const source = n, sink = n + 1, arcs = 2 * (n + m);
    const head = new Int32Array(arcs), next = new Int32Array(arcs), first = new Int32Array(n + 2).fill(-1);
    const capacity = new Float64Array(arcs);
    let used = 0;
    const arc = (from, to, cap) => {
        head[used] = to;
        capacity[used] = cap;
        next[used] = first[from];
        first[from] = used++;
        head[used] = from;
        capacity[used] = 0;
        next[used] = first[to];
        first[to] = used++;
        return used - 2;
    };
    const terminal = new Int32Array(n);
    for (let v = 0; v < n; v++)
        terminal[v] = side[v] === 0 ? arc(source, v, weights[v]) : arc(v, sink, weights[v]);
    const middle = new Int32Array(m);
    edges.forEach(([a, b], i) => {
        const [l, r] = side[a] === 0 ? [a, b] : [b, a];
        // Unbounded, so a minimum cut never crosses a conflict edge.
        middle[i] = arc(l, r, Infinity);
        // Greedy initial flow removes most augmenting phases.
        const pushed = Math.min(capacity[terminal[l]], capacity[terminal[r]]);
        if (pushed > 0)
            for (const x of [terminal[l], middle[i], terminal[r]]) {
                capacity[x] -= pushed;
                capacity[x ^ 1] += pushed;
            }
    });
    const level = new Int32Array(n + 2), pointer = new Int32Array(n + 2), queue = new Int32Array(n + 2), path = new Int32Array(n + 2);
    const layers = () => {
        level.fill(-1);
        level[source] = 0;
        queue[0] = source;
        for (let i = 0, end = 1; i < end; i++) {
            const v = queue[i];
            for (let e = first[v]; e >= 0; e = next[e]) {
                const u = head[e];
                if (capacity[e] > 0 && level[u] === -1) {
                    level[u] = level[v] + 1;
                    queue[end++] = u;
                }
            }
        }
        return level[sink] !== -1;
    };
    while (layers()) {
        pointer.set(first);
        let length = 0, v = source;
        for (;;) {
            if (v === sink) {
                let amount = Infinity;
                for (let i = 0; i < length; i++)
                    amount = Math.min(amount, capacity[path[i]]);
                for (let i = 0; i < length; i++) {
                    capacity[path[i]] -= amount;
                    capacity[path[i] ^ 1] += amount;
                }
                length = 0;
                v = source;
                continue;
            }
            let e = pointer[v];
            while (e >= 0 && !(capacity[e] > 0 && level[head[e]] === level[v] + 1))
                e = next[e];
            pointer[v] = e;
            if (e >= 0) {
                path[length++] = e;
                v = head[e];
                continue;
            }
            if (v === source)
                break;
            level[v] = -1;
            v = head[path[--length] ^ 1];
        }
    }
    // `level` is now the residual reachability from the source: the independent set is reachable left + unreachable right.
    const selected = [];
    let value = 0;
    for (let v = 0; v < n; v++)
        if ((side[v] === 0) === (level[v] !== -1)) {
            selected.push(v);
            value += weights[v];
        }
    const certificate = { version: CERTIFICATE_VERSION, weights, edges, selected, flow: Array.from(middle, (e) => capacity[e ^ 1]), value };
    checkCertificate(certificate);
    return { applicable: true, certificate };
}

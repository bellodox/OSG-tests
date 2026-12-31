import { type Certificate } from './compute-verify.js';
export type BipartiteResult = {
    applicable: true;
    certificate: Certificate;
}
/** Not bipartite: vertices of one odd cycle, in order. */
 | {
    applicable: false;
    oddCycle: number[];
};
/** `problem` uses the MVP form: positive integer weights and strictly sorted edges [a, b] with a < b. */
export declare function solveBipartite(problem: {
    weights: number[];
    edges: [number, number][];
}): BipartiteResult;

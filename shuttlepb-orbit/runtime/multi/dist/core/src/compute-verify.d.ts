export declare const computeMessages: {
    readonly format: "Compute input is not a recognised journal or trace";
    readonly record: "Compute record verification failed";
    readonly operators: "Compute operator cache does not match recomputation";
    readonly extension: "Compute run is not an append-only extension of the stored run";
    readonly missing: "Compute run not found";
    readonly asset: "Compute asset is missing or altered";
    readonly graph: "Compute graph elements differ from the stored files";
    readonly name: "Invalid compute run name";
    readonly file: "Compute file is unreadable, too large or not ASCII";
    readonly output: "Export directory already exists";
    readonly problem: "Compute problem file is invalid";
    readonly outputFile: "Output file exists or cannot be written";
};
export type ComputeFormat = 'agent-journal' | 'chain-trace' | 'mwis-certificate' | 'capability-journal' | 'proof-journal' | 'exact-v5-journal';
export type Json = any;
export interface ComputeRecord {
    id: string;
    type: string;
    props: Record<string, unknown>;
    links: {
        to: string;
        role: string;
    }[];
}
export interface VerifiedCompute {
    format: ComputeFormat;
    head: string;
    records: ComputeRecord[];
    counts: Record<string, number>;
    /** Files other than the journal itself that a replaying process needs. */
    replayFiles: Record<string, string>;
}
/** The MVP canonical form (matches its Python writer for these records): unlike OSG canon it keeps null members. */
export declare const mvpCanon: (v: Json) => string;
export declare const textSha: (text: string) => string;
export declare function verifyAgentJournal(journal: string, operators?: string): VerifiedCompute;
export declare function verifyChainTrace(trace: string): VerifiedCompute;
export declare const CERTIFICATE_VERSION = "mwis-cert-v1";
export interface Certificate {
    version: typeof CERTIFICATE_VERSION;
    weights: number[];
    edges: [number, number][];
    /** Chosen vertices, ascending. */
    selected: number[];
    /** One nonnegative integer per edge, in edge order. */
    flow: number[];
    value: number;
}
/**
 * Proves in O(vertices + edges) that `selected` is a maximum-weight independent set, on any graph.
 * Weak duality: if on every vertex the incident flow is at most its weight, then every vertex cover weighs at least
 * the total flow, so every independent set weighs at most total weight minus total flow. An independent set that
 * reaches this bound is optimal. Neither the solver nor a bipartiteness claim is trusted.
 * With `problemOnly`, only the weights and edges are validated.
 */
export declare function checkCertificate(c: Json, problemOnly?: boolean): void;
/** One self-contained certificate per line; checked without re-running any solver. */
export declare function verifyCertificates(text: string): VerifiedCompute;
export declare function verifyCompute(journal: string, operators?: string): VerifiedCompute;

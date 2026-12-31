import { type AssetPort, type GraphPort } from '../../contracts/src/index.js';
export * from './compute-verify.js';
export * from './compute-bipartite.js';
interface FileRef {
    sha256: string;
    bytes: number;
}
export interface ComputeRun {
    name: string;
    format: string;
    head: string;
    counts: Record<string, number>;
    journal: FileRef;
    journalManifest?: FileRef;
    operators?: FileRef;
}
/** Verify and store a run in one commit. Importing again is a no-op, or an update if the files only grew. */
export declare function importRun(store: GraphPort, assets: AssetPort, name: string, journal: string, operators?: string, expectedHead?: string, expectedFormat?: string): Promise<{
    name: string;
    format: import("./compute-verify.js").ComputeFormat;
    commitId: string;
    noop: boolean;
    changes: number;
    counts: Record<string, number>;
}>;
export declare function syncCapabilityRun(store: GraphPort, assets: AssetPort, name: string, base: FileRef | null, suffix: string, target: FileRef): Promise<{
    counts: {
        [x: string]: number;
    };
    journal: FileRef;
    name: string;
    format: import("./compute-verify.js").ComputeFormat;
    commitId: string;
    noop: boolean;
    changes: number;
}>;
export declare function listRuns(store: GraphPort): Promise<ComputeRun[]>;
/** Graph integrity, immutable assets, mathematical re-check, and graph projection. */
export declare function verifyRuns(store: GraphPort, assets: AssetPort, name?: string): Promise<{
    verified: boolean;
    graphCommitId: string;
    runs: ({
        verification: string;
        exact_numeric_proof: boolean;
        name: string;
        format: import("./compute-verify.js").ComputeFormat;
        journal: {
            sha256: string;
            bytes: number;
        };
        counts: Record<string, number>;
        elements: number;
    } | {
        verification: string;
        name: string;
        format: import("./compute-verify.js").ComputeFormat;
        journal: {
            sha256: string;
            bytes: number;
        };
        counts: Record<string, number>;
        elements: number;
    } | {
        name: string;
        format: import("./compute-verify.js").ComputeFormat;
        journal: {
            sha256: string;
            bytes: number;
        };
        counts: Record<string, number>;
        elements: number;
    })[];
}>;
/** Byte-identical replay files from the same verified snapshot; no repeated proof execution. */
export declare function exportRunSnapshot(store: GraphPort, assets: AssetPort, name: string): Promise<{
    graphCommitId: string;
    files: Record<string, string>;
}>;
export declare function exportRun(store: GraphPort, assets: AssetPort, name: string): Promise<Record<string, string>>;
/** Discover exact receipts across stored runs on one verified graph snapshot.
 * Match by content identity, not by an unverified semantic similarity score.
 * Verify the full source journal of every returned run before exposing a match.
 */
export declare function findExactReceipts(store: GraphPort, assets: AssetPort, query: {
    modelId?: string;
    receiptId?: string;
    kind?: string;
    limit?: number;
}): Promise<{
    head: string;
    matches: Record<string, unknown>[];
    verification: string;
}>;

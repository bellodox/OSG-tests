import type { GraphRow } from '../../contracts/src/index.js';
/** Turns text into unit-length vectors. The graph never depends on one: embeddings only add search candidates. */
export interface Embedder {
    readonly id: string;
    readonly dimension: number;
    embed(texts: string[]): Promise<Float32Array[]>;
}
/** Derived, rebuildable vectors keyed by element id. `data` holds `keys.length * dimension` floats. */
export interface VectorIndex {
    model: string;
    dimension: number;
    keys: string[];
    /** Digest of the text each vector was made from; a vector is used only while the element still yields the same text. */
    hashes: string[];
    data: Float32Array;
}
export interface VectorStorage {
    read(): Promise<VectorIndex | null>;
    write(index: VectorIndex): Promise<void>;
}
/** What the search needs at query time. The query is embedded lazily so a missing model costs nothing until used. */
export interface QueryVectors {
    index: VectorIndex;
    embedQuery(text: string): Promise<Float32Array | null>;
}
/** The text that stands for an element in the vector index, or null for elements that are not embedded (files, directories, edges). */
export declare function embeddableText(row: GraphRow): string | null;
export declare const textDigest: (text: string) => string;
export interface EmbedReport {
    total: number;
    embedded: number;
    reused: number;
    remaining: number;
    removed: number;
    skippedZero: number;
}
/**
 * Brings the index up to date with the current state. Vectors whose text is unchanged are kept.
 * Stops starting new batches after `deadlineMs` and reports what remains, so a later run continues where this one ended.
 */
export declare function buildIndex(state: Map<string, GraphRow>, embedder: Embedder, previous: VectorIndex | null, options?: {
    deadlineMs?: number;
    batch?: number;
    now?: () => number;
}): Promise<{
    index: VectorIndex;
    report: EmbedReport;
}>;
/** Actual bounded cosine, including Float32 unit-rounding error; invalid indexes/queries never add rank. */
export declare function nearest(index: VectorIndex, query: Float32Array, limit: number): {
    key: string;
    hash: string;
    similarity: number;
}[];
/** Versioned rebuildable format: bound JSON metadata plus an owned snapshot of little-endian float bytes. */
export declare function encodeIndex(index: VectorIndex): {
    header: string;
    data: Uint8Array;
};
/** Old, torn, mixed or invalid caches are misses. Only an explicit embed command rebuilds them; graph format is unrelated. */
export declare function decodeIndex(header: unknown, data: Uint8Array): VectorIndex | null;

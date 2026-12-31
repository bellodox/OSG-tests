import type { Proposal } from '../../core/src/graph.js';
export interface Scan {
    facts: Proposal[];
    warnings: {
        code: string;
        message: string;
    }[];
    files: number;
}
/** Derived, rebuildable per-file parse results. Never authoritative; the graph is. */
export interface ScanCache {
    load(): Promise<unknown>;
    save(value: unknown): Promise<void>;
}
export interface ScanOptions {
    cache?: ScanCache;
    cochange?: boolean;
}
/** Resolve one currently eligible source without scanning, hashing or reading its content. */
export declare function readableSource(workspace: string, relative: string): Promise<string | null>;
/** Files that changed together in recent git history. Silent when git is unavailable. */
export declare function readCochange(root: string, known: Set<string>): Promise<Map<string, number>>;
export declare function scan(workspace: string, options?: ScanOptions): Promise<Scan>;

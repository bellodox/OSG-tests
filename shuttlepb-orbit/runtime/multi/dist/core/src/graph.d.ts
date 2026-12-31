import { type Element, type GraphPort, type GraphRow } from '../../contracts/src/index.js';
export type Proposal = Omit<Element, 'content_hash' | 'supersedes'> & {
    supersedes?: string | null;
};
export interface Snapshot {
    rows: GraphRow[];
    commits: Map<string, GraphRow>;
    reachable: Set<string>;
    state: Map<string, GraphRow>;
}
export declare function readParents(row: GraphRow): string[];
export declare function resolveCommit(rows: GraphRow[], selector: string): string;
export declare function reach(commits: Map<string, GraphRow>, head: string): Set<string>;
export declare function snapshot(rows: GraphRow[], at: string, validAt?: number | null): Snapshot;
export declare function prepare(open: Map<string, GraphRow>, proposed: Proposal[]): Element[];
export interface CommitResult {
    commitId: string;
    noop: boolean;
    idempotent: boolean;
    count: number;
}
export interface HeadView {
    head: string;
    state: Map<string, GraphRow>;
    commits: Map<string, GraphRow>;
}
export declare function commit(store: GraphPort, proposals: Proposal[], actor: string, branch?: string, expected?: string, view?: HeadView): Promise<CommitResult>;
/** Accounting is pure; physical cleanup remains an explicit adapter operation. */
export declare function orphanReport(rows: GraphRow[], now?: number): {
    commits: number;
    rows: number;
    eligible: string[];
};
export declare function verify(rows: GraphRow[], selector?: string): {
    commits: number;
    elements: number;
};

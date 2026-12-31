import { type GraphPort } from '../../contracts/src/index.js';
import { commit, type Proposal } from './graph.js';
import { type StateCache } from './state.js';
export interface SyncOptions {
    cache?: StateCache; /** Compute what would change and stop before writing. */
    dryRun?: boolean;
}
type Extract = () => Promise<{
    facts: Proposal[];
    warnings: {
        code: string;
        message: string;
    }[];
    files: number;
}>;
type Warnings = {
    code: string;
    message: string;
}[];
export interface SyncPlan {
    dryRun: true;
    files: number;
    warnings: Warnings;
    renamed: number;
    retired: number;
    added: number;
    proposals: number;
}
export type SyncResult = Awaited<ReturnType<typeof commit>> & {
    files: number;
    warnings: Warnings;
    renamed: number;
};
export declare function sync(store: GraphPort, extract: Extract, options: SyncOptions & {
    dryRun: true;
}): Promise<SyncPlan>;
export declare function sync(store: GraphPort, extract: Extract, options?: SyncOptions & {
    dryRun?: false;
}): Promise<SyncResult>;
/** History is permanent, so obvious credentials never reach the graph. Returns the cleaned text and whether anything changed. */
export declare function redact(text: string): {
    text: string;
    changed: boolean;
};
export interface RememberOptions {
    supersedes?: string[];
    tags?: string[];
    cache?: StateCache;
    git?: {
        branch: string | null;
        revision: string | null;
    } | null;
}
export declare function remember(store: GraphPort, task: string, decision: string, outcome: string, entities: string[], options?: RememberOptions): Promise<{
    episodeId: string;
    warnings: {
        code: string;
        message: string;
    }[];
    linked: number;
    commitId: string;
    noop: boolean;
    idempotent: boolean;
    count: number;
}>;
export declare function history(store: GraphPort, entity: string, commitId?: string): Promise<{
    graphCommitId: string;
    entityId: string;
    current: boolean;
    versions: {
        rowKey: string;
        commitId: string | null;
        operation: "assert" | "retract";
        supersedes: string | null;
        contentHash: string;
        props: {
            untrusted: boolean;
            value: Record<string, unknown>;
        };
    }[];
}>;
/** What changed in the graph between two commits (ids or prefixes; `ROOT` is the empty graph). */
export declare function diff(store: GraphPort, from: string, to: string): Promise<{
    from: string;
    to: string;
    added: {
        count: number;
        ids: string[];
        truncated: boolean;
    };
    removed: {
        count: number;
        ids: string[];
        truncated: boolean;
    };
    changed: {
        count: number;
        ids: string[];
        truncated: boolean;
    };
    edges: {
        added: number;
        removed: number;
        changed: number;
    };
}>;
export {};

import { type GraphPort } from '../../contracts/src/index.js';
import { type StateCache } from './state.js';
import { type QueryVectors } from './embedding.js';
/** Lowercase word pieces: camelCase, snake_case, kebab-case and paths split; the joined identifier is kept too. */
export declare function tokenize(text: string): string[];
export interface ContextItem {
    elementId: string;
    kind: string;
    provenance: {
        status: string;
        actor: string | null;
        commitId: string;
        observedAt: string | null;
        supersededBy?: string;
        newerOnSameEntity?: string[];
        anchors?: 'ok' | 'changed' | 'missing';
        git?: {
            branch: string | null;
            revision: string | null;
            otherBranch: boolean;
        };
    };
    reason: {
        via?: string;
        edge?: string | null;
        hops: number;
        score: number;
        seed?: 'keyword' | 'meaning' | 'both';
    };
    citation: {
        path: string;
        startLine: number;
        endLine: number;
        sourceHash: string | null;
        stale: boolean;
    } | null;
    snippet?: {
        untrusted: true;
        value: string;
    };
    data: {
        untrusted: true;
        value: Record<string, unknown>;
    };
}
export interface ContextOptions {
    cache?: StateCache;
    /** Answer from the graph as it was at this commit (id or prefix of at least 12 characters). */
    atCommit?: string;
    /** Valid-time read: facts that were true at this instant, in microseconds since the epoch. */
    atTime?: number;
    /** Return up to a dozen source lines for cited items that are still fresh. */
    source?: (path: string, startLine: number, endLine: number) => Promise<string | null>;
    currentBranch?: string | null;
    now?: number;
    /** Optional meaning-based candidates. Used only for task queries; the keyword search runs either way. */
    vectors?: QueryVectors;
}
/** Cosine similarity below which a vector match is ignored. A starting value; tune it against recall measurements. */
export declare const minSimilarity = 0.35;
export declare function context(store: GraphPort, query: string, maxTokens: number, stale: (path: string, sourceHash: string | null) => Promise<boolean>, entity?: string, options?: ContextOptions): Promise<{
    asOf?: {
        commitId?: string;
        time?: string;
    } | undefined;
    graphCommitId: string;
    items: ContextItem[];
    estimatedTokens: number;
    maxTokens: number;
}>;

import { type GraphPort } from '../../contracts/src/index.js';
/** Host-owned immutable assets. put must durably publish bytes before resolving. */
export interface WorldAssets {
    put(bytes: Uint8Array): Promise<string>;
    get(hash: string): Promise<Uint8Array>;
}
export interface WorldRecord {
    sequence: number;
    step: number;
    timeMicros: number;
    entityId: string;
    frameId: string;
    operation: 'state' | 'delete';
    marked: boolean;
    payload: Uint8Array;
}
export interface WorldSegment {
    schema: 1;
    runId: string;
    epoch: number;
    assetHash: string;
    previousAssetHash: string | null;
    firstSequence: number;
    lastSequence: number;
    firstTimeMicros: number;
    lastTimeMicros: number;
    lastStep: number;
    count: number;
    entityIds: string[];
    markedSequences: number[];
}
export interface WorldRevision {
    head: string;
    generation: number;
}
/** Bounded, versioned binary segment. Floating-point payloads remain opaque bytes. */
export declare function encodeWorldRecords(records: WorldRecord[]): Uint8Array;
export declare function decodeWorldRecords(bytes: Uint8Array): WorldRecord[];
/** One instance serves concurrent clients; all mutations serialize, reads pin immutable revisions.
 * Other process writers retain the existing graph head CAS. Call refresh to observe them.
 * It is an application broker, not distributed consensus or an authentication boundary.
 */
export declare class WorldGraph {
    private store;
    private assets;
    private view;
    private entries;
    private queue;
    private pending;
    private listeners;
    private constructor();
    static open(store: GraphPort, assets: WorldAssets): Promise<WorldGraph>;
    private reload;
    private serial;
    private visible;
    get revision(): WorldRevision;
    subscribe(listener: (revision: WorldRevision) => void): () => void;
    refresh(): Promise<WorldRevision>;
    private publish;
    append(runId: string, epoch: number, records: WorldRecord[], expectedHead?: string): Promise<WorldRevision & {
        assetHash: string;
        idempotent: boolean;
    }>;
    /** Graph-native entity/frame links complement the dense exact-state byte assets. */
    entities(): {
        head: string;
        entities: Record<string, unknown>[];
    };
    /** Sparse event index: reads only assets with marked records, never the dense trajectory. */
    marked({ runId, epoch, timeMicros, head }: {
        runId: string;
        epoch: number;
        timeMicros?: number;
        head?: string;
    }): Promise<{
        head: string;
        records: WorldRecord[];
    }>;
    /** Bounded, head-pinned marked history. A cursor is the next sample sequence in the chosen direction. */
    markedPage({ runId, epoch, timeMicros, head, direction, fromSequence, limit }: {
        runId: string;
        epoch: number;
        timeMicros?: number;
        head?: string;
        direction?: 'forward' | 'backward';
        fromSequence?: number;
        limit?: number;
    }): Promise<{
        head: string;
        records: WorldRecord[];
        nextSequence: number;
    } | {
        head: string;
        records: WorldRecord[];
        nextSequence: null;
    }>;
    /** Separate namespaces for agent/browser annotations. Never accepts arbitrary physical proposals. */
    annotate(clientId: string, id: string, value: {
        text: string;
    }, expectedHead: string): Promise<WorldRevision>;
    annotations(head?: string): {
        head: string;
        items: Record<string, unknown>[];
    };
    streams(head?: string): {
        head: string;
        streams: {
            runId: string;
            epoch: number;
            firstTimeMicros: number;
            lastTimeMicros: number;
            samples: number;
            generation: number;
        }[];
    };
    /** Paged exact history. Clients carry both head and nextSequence across pages. */
    first({ runId, epoch, entityId, head }: {
        runId: string;
        epoch: number;
        entityId: string;
        head?: string;
    }): Promise<WorldRecord | null>;
    /** Paged exact history. Clients carry both head and nextSequence across pages. */
    range({ runId, epoch, fromSequence, limit, head }: {
        runId: string;
        epoch: number;
        fromSequence?: number;
        limit?: number;
        head?: string;
    }): Promise<{
        head: string;
        records: WorldRecord[];
        nextSequence: number | null;
    }>;
    /** Pure read. The selected commit and entry list stay fixed across all asset awaits. */
    read({ runId, epoch, timeMicros, head }: {
        runId: string;
        epoch: number;
        timeMicros?: number;
        head?: string;
    }): Promise<{
        head: string;
        records: WorldRecord[];
        segmentsRead: number;
    }>;
}

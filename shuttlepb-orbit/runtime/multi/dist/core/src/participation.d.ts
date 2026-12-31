import { type GraphPort } from '../../contracts/src/index.js';
export declare const participationProtocol = "osg-participation-1";
export interface ActivityRequest {
    sessionId: string;
    requestId: string;
    contextId: string;
    activityId: string;
    action: 'start' | 'note' | 'finish';
    text: string;
    expectedVersion: string | null;
    requires?: {
        elementId: string;
        version: string | null;
    }[];
}
export interface ActivityResult {
    head: string;
    appliedHead: string;
    activityId: string;
    version: string;
    idempotent: boolean;
}
/** Generic peer activities, not approval, physics control, authentication or distributed consensus.
 * Hosts supply a trusted actor identity. Every mutation validates against the same revision as its CAS.
 */
export declare class ParticipationGraph {
    private store;
    private queue;
    private pending;
    private cached?;
    private indexed?;
    private contextRows;
    constructor(store: GraphPort);
    private view;
    list({ contextId, head, limit, after, state, actor, activityId }?: {
        contextId?: string;
        head?: string;
        limit?: number;
        after?: string;
        state?: string;
        actor?: string;
        activityId?: string;
    }): Promise<{
        head: string;
        items: any[];
        truncated: boolean;
        nextAfter: any;
    }>;
    /** Changes after an accepted ancestor. Only changed activity IDs are inspected from the pinned state.
     * Cold verification still verifies the graph; no persisted cursor or external cache is trusted. */
    changes(contextId: string, since: string, head?: string): Promise<{
        head: string;
        items: any[];
    }>;
    /** Read exact immutable activity versions, including superseded versions. */
    activityVersions(versions: string[], head?: string): Promise<any[]>;
    /** Resolve multiple historical codebooks from one verified head and one activity history read. */
    historicalContext(contextId: string, actor: string, heads: string[], head?: string): Promise<Map<string, any[]>>;
    /** Look up committed request receipts for retry after process replacement. */
    operation(actor: string, sessionId: string, requestId: string): Promise<{
        head: string;
        elementId: string;
        version: string;
        activity: any;
    } | null>;
    submit(actor: string, input: ActivityRequest): Promise<ActivityResult>;
}

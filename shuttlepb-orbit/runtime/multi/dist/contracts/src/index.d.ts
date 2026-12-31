export interface Extent {
    frame_id: string | null;
    t: number[] | null;
    q: number[] | null;
    ext_min: number[] | null;
    ext_max: number[] | null;
}
export interface Element {
    element_id: string;
    kind: string;
    op: 'assert' | 'retract';
    status: 'observed' | 'hypothesis' | 'approved' | 'policy';
    src: string | null;
    dst: string | null;
    predicate: string | null;
    extent: Extent | null;
    props: Record<string, unknown> | null;
    source_hash: string | null;
    valid_from: number | null;
    valid_to: number | null;
    observed_at: number | null;
    supersedes: string | null;
    content_hash: string;
}
export interface GraphRow extends Omit<Element, 'props'> {
    row_key: string;
    row_type: 'elem' | 'commit' | 'head';
    props: string | null;
    commit_id: string | null;
    branch: string | null;
    parents: string | null;
    delta_hash: string | null;
    actor: string | null;
    generation: number | null;
    committed_at: number | null;
    source_git_revision: string | null;
    head: string | null;
}
export interface GraphPort {
    rows(): Promise<GraphRow[]>;
    head(branch: string): Promise<string | null>;
    publish(rows: GraphRow[], expectedHead: string): Promise<boolean>;
    /** Commit rows only: one per commit, so cheap regardless of element history. */
    commitRows(): Promise<GraphRow[]>;
    /** Optional narrow lookup for a publication acknowledgement; no history scan. */
    commitRow?(id: string): Promise<GraphRow | null>;
    /** Element rows written by the given commits (ids must match c + 64 hex). */
    rowsOfCommits(ids: string[], kind?: string): Promise<GraphRow[]>;
    /** Element rows of one kind, for example every episode or every about edge. */
    rowsOfKind(kind: string): Promise<GraphRow[]>;
    /** Every stored version of one element. */
    rowsOfElement(elementId: string): Promise<GraphRow[]>;
    /** Explicit maintenance only: delete old, unreachable commits and their elements. */
    deleteOrphans?(ids: string[]): Promise<number>;
    /** Release file handles, for example before the store directory is renamed. */
    close?(): void;
}
export declare function blankRow(values: Partial<GraphRow> & Pick<GraphRow, 'row_key' | 'row_type'>): GraphRow;
export declare class OsgError extends Error {
    readonly code: string;
    readonly details: Record<string, unknown>;
    constructor(code: string, message: string, details?: Record<string, unknown>);
}
/** Immutable content-addressed text files referenced from the graph by SHA-256. */
export interface AssetPort {
    put(text: string): Promise<string>;
    get(sha256: string): Promise<string>;
}

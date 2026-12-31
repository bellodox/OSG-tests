import { type GraphPort, type GraphRow } from '../../contracts/src/index.js';
import { type HeadView } from './graph.js';
/** Derived cache of the current state at one commit. Rebuildable; never authoritative. */
export interface StateCache {
    read(): Promise<unknown>;
    write(value: unknown): Promise<void>;
}
/** Apply one commit's rows to a state in place, matching snapshot() for rows without valid_to. */
export declare function applyDelta(state: Map<string, GraphRow>, rows: GraphRow[]): void;
/** Current state at the head of main: from the cache plus the commits written since, else from all rows. */
export declare function headView(store: GraphPort, cache?: StateCache): Promise<HeadView>;

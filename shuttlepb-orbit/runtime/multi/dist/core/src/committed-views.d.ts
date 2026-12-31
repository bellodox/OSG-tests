import type { GraphPort } from '../../contracts/src/index.js';
import type { HeadView } from './graph.js';
export declare function rememberCommittedView(store: GraphPort, view: HeadView): void;
export declare function committedView(store: GraphPort, head: string): HeadView | undefined;

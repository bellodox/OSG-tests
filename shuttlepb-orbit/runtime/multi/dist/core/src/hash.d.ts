import type { Element } from '../../contracts/src/index.js';
export declare function canon(value: unknown): string;
export declare function hash(value: unknown): string;
export declare function contentHash(element: Omit<Element, 'content_hash'>): string;
export declare function escapeComponent(value: string): string;
export declare function sourcePath(path: string): string;

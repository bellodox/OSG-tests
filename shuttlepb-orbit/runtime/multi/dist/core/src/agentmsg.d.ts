import type { ParticipationGraph } from './participation.js';
export declare const agentMsgProtocol = "osg-agentmsg-1";
export declare const agentMsgMessages: {
    readonly verb: "Invalid verb";
    readonly types: "Invalid field types";
    readonly template: "Invalid template";
    readonly record: "Invalid message record";
    readonly unknownVerb: "Unknown verb";
    readonly fields: "Fields do not match the verb";
    readonly author: "Only the codebook actor may define verbs";
    readonly long: "Record longer than one batch";
    readonly translation: "Invalid translation metadata";
    readonly dependency: "Invalid answer dependency";
    readonly answers: "Too many answer dependencies";
    readonly cursor: "Invalid cursor";
    readonly empty: "No records";
    readonly identity: "Invalid message identity";
    readonly key: "Invalid send key";
    readonly retry: "Send key reused with different content";
    readonly interleaved: "Cannot resume interrupted send after another batch";
};
export interface VerbDefinition {
    types: string[];
    template: string;
    version: string;
}
export type Codebook = Map<string, VerbDefinition>;
export interface DecodedRecord {
    verb: string;
    fields: string[];
    known: boolean;
    plain: string | null;
}
export interface ReceivedRecord extends Partial<DecodedRecord> {
    definitionVersion?: string;
    actor: string;
    seq: number;
    gap: boolean;
    elementId: string;
    version: string;
    line: string;
    error?: string;
}
export interface Dependency {
    elementId: string;
    version: string;
}
/** Seed codebook: [verb, field types (h hash, i integer, s symbol), plain-word template]. */
export declare const seedVerbs: [string, string, string][];
export declare function parseTypes(text: string): string[];
export declare function encode(book: Codebook, verb: string, fields: (string | number)[]): string;
export declare function decode(book: Codebook, line: string): DecodedRecord;
export interface ChannelOptions {
    actor: string;
    contextId: string;
    sessionId?: string;
    codebookActor?: string;
    pageSize?: number;
}
export declare class Channel {
    private graph;
    readonly actor: string;
    readonly ctx: string;
    private sid;
    readonly cbActor: string;
    seq: number;
    tail: Dependency | null;
    private pageSize;
    constructor(graph: ParticipationGraph, options: ChannelOptions);
    private all;
    /** Resume this actor's chain (seq and tail) from the graph. */
    open(): Promise<this>;
    /** The codebook at a pinned head (default current). Only the codebook actor's entries are trusted. */
    loadBook(head?: string): Promise<{
        book: Codebook;
        head: string;
    }>;
    define(verb: string, types: string, template: string): Promise<{
        noop: boolean;
        version: string;
        head: string | null;
    }>;
    seed(): Promise<void>;
    /** Send records. `answers` are the exact element versions this message depends on; a stale version is refused, never refreshed. */
    send(lines: string[], answers?: Dependency[], sendKey?: string): Promise<{
        seq: number;
        elementId: string;
        version: string;
        head: string;
        idempotent: boolean;
        records: number;
    }[]>;
    /** With sinceHead, inspect only activities changed since the caller's previous pinned read. */
    receive(head?: string, cursor?: Record<string, number>, sinceHead?: string): Promise<{
        head: string;
        codebook: {
            [k: string]: {
                types: string;
                template: string;
            };
        };
        records: ReceivedRecord[];
        cursor: {
            [k: string]: number;
        };
    }>;
    /** A translation stored beside a message (never replacing it), with model, prompt hash and input commit. */
    translate(message: Dependency, text: string, meta: {
        model: string;
        promptHash: string;
        inputCommit: string;
    }): Promise<{
        head: any;
        version: any;
        elementId: any;
    }>;
}
export declare function parseCursor(text: string | undefined): Record<string, number>;
export declare function parseAnswers(text: string | undefined): Dependency[];

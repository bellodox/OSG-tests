// Copyright 2026 Vlad Bellomorski
// SPDX-License-Identifier: Apache-2.0
import { OsgError } from '../../contracts/src/index.js';
import { hash } from './hash.js';
import { commit, snapshot, reach, verify, readParents } from './graph.js';
import { applyDelta } from './state.js';
import { committedView, rememberCommittedView } from './committed-views.js';
export const participationProtocol = 'osg-participation-1';
const valid = (ok, message) => { if (!ok)
    throw new OsgError('INVALID_ACTIVITY', message); };
const identifier = (value) => typeof value === 'string' && value.length > 0 && value.length <= 256;
const activityKey = (actor, contextId, activityId) => `shared:activity:${hash({ actor, contextId, activityId })}`;
const props = (row) => JSON.parse(row.props);
const fact = (element_id, kind, value) => ({
    element_id, kind, op: 'assert', status: 'hypothesis', props: value, src: null, dst: null,
    predicate: null, extent: null, source_hash: null, valid_from: null, valid_to: null, observed_at: null
});
/** Generic peer activities, not approval, physics control, authentication or distributed consensus.
 * Hosts supply a trusted actor identity. Every mutation validates against the same revision as its CAS.
 */
export class ParticipationGraph {
    store;
    queue = Promise.resolve();
    pending = 0;
    cached;
    indexed;
    contextRows(view, context) {
        if (this.indexed?.view !== view) {
            const contexts = new Map();
            for (const row of view.state.values()) {
                if (row.kind !== 'shared_activity')
                    continue;
                const key = props(row).contextId;
                if (!contexts.has(key))
                    contexts.set(key, new Set());
                contexts.get(key).add(row.element_id);
            }
            this.indexed = { view, contexts };
        }
        return [...(this.indexed.contexts.get(context) ?? [])].map(id => view.state.get(id));
    }
    constructor(store) {
        this.store = store;
    }
    async view(head) {
        // In-memory state is derived only from acknowledged immutable graph rows.
        // External publication invalidates it; no editable disk cache is trusted.
        {
            const current = await this.store.head('main');
            if (current === this.cached?.head && (head === undefined || current === head))
                return this.cached;
            const shared = current && (head === undefined || current === head) ? committedView(this.store, current) : undefined;
            if (shared) {
                this.cached = shared;
                return shared;
            }
        }
        const rows = await this.store.rows();
        const at = head ?? rows.find(r => r.row_type === 'head' && r.branch === 'main')?.head;
        if (!at)
            throw new OsgError('NOT_INITIALIZED', 'Missing main head');
        if (head !== undefined) {
            const accepted = rows.find(r => r.row_type === 'head' && r.branch === 'main')?.head;
            const commits = new Map(rows.filter(r => r.row_type === 'commit').map(r => [r.commit_id, r]));
            valid(!!accepted && (head === 'ROOT' || reach(commits, accepted).has(head)), 'Head is not accepted main history');
        }
        verify(rows, at);
        const resolved = snapshot(rows, at);
        const view = { head: at, state: resolved.state, commits: resolved.commits };
        if (head === undefined || at === rows.find(r => r.row_type === 'head' && r.branch === 'main')?.head) {
            this.cached = view;
            rememberCommittedView(this.store, view);
        }
        return view;
    }
    async list({ contextId, head, limit = 256, after, state, actor, activityId } = {}) {
        valid(Number.isSafeInteger(limit) && limit > 0 && limit <= 1000, 'Invalid activity limit');
        valid(after === undefined || (typeof after === 'string' && /^shared:activity:[0-9a-f]{64}$/.test(after) && head !== undefined), 'Activity cursor requires a pinned head');
        valid(state === undefined || ['active', 'finished'].includes(state), 'Invalid activity state');
        const view = await this.view(head);
        const items = (contextId === undefined ? [...view.state.values()] : this.contextRows(view, contextId)).filter(r => r.kind === 'shared_activity')
            .map(r => ({ ...props(r), elementId: r.element_id, version: r.row_key, status: 'hypothesis', untrusted: true }))
            .filter(r => contextId === undefined || r.contextId === contextId)
            .filter(r => (state === undefined || r.state === state) && (actor === undefined || r.actor === actor) && (activityId === undefined || r.activityId === activityId) && (after === undefined || r.elementId > after))
            .sort((a, b) => a.elementId < b.elementId ? -1 : a.elementId > b.elementId ? 1 : 0);
        return { head: view.head, items: items.slice(0, limit), truncated: items.length > limit,
            nextAfter: items.length > limit ? items[limit - 1].elementId : null };
    }
    /** Changes after an accepted ancestor. Only changed activity IDs are inspected from the pinned state.
     * Cold verification still verifies the graph; no persisted cursor or external cache is trusted. */
    async changes(contextId, since, head) {
        const view = await this.view(head);
        if (since === view.head)
            return { head: view.head, items: [] };
        const seen = new Set(), pending = [view.head];
        let found = since === 'ROOT';
        while (pending.length) {
            const id = pending.pop();
            if (id === since) {
                found = true;
                continue;
            }
            if (id === 'ROOT' || seen.has(id))
                continue;
            const row = view.commits.get(id);
            valid(row, 'Head is not accepted main history');
            seen.add(id);
            pending.push(...readParents(row));
        }
        valid(found, 'Head is not accepted main history');
        // A merge may reach an older side of the ancestor through another parent.
        if ([...seen].some(id => readParents(view.commits.get(id)).length > 1)) {
            for (const id of reach(view.commits, since))
                seen.delete(id);
        }
        const ids = new Set((await this.store.rowsOfCommits([...seen], 'shared_activity')).filter(r => r.kind === 'shared_activity').map(r => r.element_id));
        const items = [...ids].map(id => view.state.get(id)).filter(r => r?.kind === 'shared_activity')
            .map(r => ({ ...props(r), elementId: r.element_id, version: r.row_key, status: 'hypothesis', untrusted: true }))
            .filter(r => r.contextId === contextId);
        return { head: view.head, items };
    }
    /** Read exact immutable activity versions, including superseded versions. */
    async activityVersions(versions, head) {
        const view = await this.view(head);
        const wanted = new Set(versions);
        const commits = new Set(), current = [];
        for (const v of wanted) {
            valid(/^shared:activity:[0-9a-f]{64}@c[0-9a-f]{64}$/.test(v), 'Invalid activity version');
            const at = v.lastIndexOf('@');
            const row = view.state.get(v.slice(0, at));
            if (row?.row_key === v && row.kind === 'shared_activity')
                current.push(row);
            else
                commits.add(v.slice(at + 1));
        }
        const accepted = commits.size ? reach(view.commits, view.head) : new Set();
        const rows = [...current, ...await this.store.rowsOfCommits([...commits].filter(id => accepted.has(id)), 'shared_activity')];
        return [...new Map(rows.filter(r => r.kind === 'shared_activity' && wanted.has(r.row_key)).map(r => [r.row_key, r])).values()]
            .map(r => ({ ...props(r), elementId: r.element_id, version: r.row_key, status: 'hypothesis', untrusted: true }));
    }
    /** Resolve multiple historical codebooks from one verified head and one activity history read. */
    async historicalContext(contextId, actor, heads, head) {
        const view = await this.view(head);
        const accepted = reach(view.commits, view.head);
        const rows = await this.store.rowsOfKind('shared_activity');
        const ids = new Set(rows.filter(r => r.props !== null && props(r)?.contextId === contextId && props(r)?.actor === actor).map(r => r.element_id));
        const history = [...view.commits.values(), ...rows.filter(r => ids.has(r.element_id) && accepted.has(r.commit_id))];
        const result = new Map();
        for (const at of new Set(heads)) {
            valid(at === 'ROOT' || accepted.has(at), 'Head is not accepted main history');
            result.set(at, [...snapshot(history, at).state.values()].map(r => ({ ...props(r), version: r.row_key })));
        }
        return result;
    }
    /** Look up committed request receipts for retry after process replacement. */
    async operation(actor, sessionId, requestId) {
        const view = await this.view();
        const id = `shared:operation:${hash({ actor, sessionId, requestId })}`;
        const row = view.state.get(id);
        if (!row)
            return null;
        const elementId = props(row).activityId;
        const version = `${elementId}@${row.commit_id}`;
        const activity = (await this.activityVersions([version], view.head))[0];
        if (!activity)
            throw new OsgError('VERIFY_FAILED', 'Missing activity publication metadata');
        return { head: row.commit_id, elementId, version, activity };
    }
    submit(actor, input) {
        valid(identifier(actor) && input !== null && typeof input === 'object', 'Invalid activity actor or request');
        for (const value of [input.sessionId, input.requestId, input.contextId, input.activityId])
            valid(identifier(value), 'Invalid activity identity');
        valid(['start', 'note', 'finish'].includes(input.action), 'Invalid activity action');
        valid(typeof input.text === 'string' && input.text.length > 0 && input.text.length <= 8192, 'Invalid activity text');
        valid(input.expectedVersion === null || (typeof input.expectedVersion === 'string' && input.expectedVersion.length <= 2048), 'Invalid activity version');
        const requires = input.requires ?? [];
        valid(Array.isArray(requires) && requires.length <= 32, 'Invalid activity dependencies');
        for (const r of requires)
            valid(r && typeof r.elementId === 'string' && r.elementId.length > 0 && r.elementId.length <= 1024 &&
                (r.version === null || (typeof r.version === 'string' && r.version.length <= 2048)), 'Invalid activity dependency');
        valid(new Set(requires.map(r => r.elementId)).size === requires.length, 'Duplicate activity dependency');
        // Own and normalize all caller data before it enters the asynchronous queue.
        const request = { sessionId: input.sessionId, requestId: input.requestId, contextId: input.contextId,
            activityId: input.activityId, action: input.action, text: input.text, expectedVersion: input.expectedVersion,
            requires: requires.map(r => ({ elementId: r.elementId, version: r.version })).sort((a, b) => a.elementId.localeCompare(b.elementId)) };
        const fingerprint = hash({ actor, ...request, protocol: participationProtocol });
        const operationId = `shared:operation:${hash({ actor, sessionId: request.sessionId, requestId: request.requestId })}`;
        const id = activityKey(actor, request.contextId, request.activityId);
        if (this.pending >= 64)
            return Promise.reject(new OsgError('ACTIVITY_BUSY', 'Activity queue is full'));
        this.pending++;
        const work = this.queue.then(async () => {
            for (let attempt = 0; attempt < 8; attempt++) {
                const view = await this.view();
                const previous = view.state.get(operationId);
                if (previous) {
                    if (props(previous).fingerprint !== fingerprint)
                        throw new OsgError('ACTIVITY_CONFLICT', 'Request ID reused with different content');
                    return { head: view.head, appliedHead: previous.commit_id, activityId: id,
                        version: `${id}@${previous.commit_id}`, idempotent: true };
                }
                const current = view.state.get(id);
                if ((current?.row_key ?? null) !== request.expectedVersion)
                    throw new OsgError('ACTIVITY_CONFLICT', 'Activity version changed');
                if (request.action === 'start' ? !!current : !current || props(current).state !== 'active')
                    throw new OsgError('ACTIVITY_CONFLICT', 'Activity lifecycle conflict');
                for (const dependency of request.requires) {
                    if ((view.state.get(dependency.elementId)?.row_key ?? null) !== dependency.version)
                        throw new OsgError('ACTIVITY_CONFLICT', 'Activity dependency changed');
                }
                const value = { protocol: participationProtocol, actor, contextId: request.contextId, activityId: request.activityId,
                    sessionId: request.sessionId, state: request.action === 'finish' ? 'finished' : 'active', text: request.text,
                    startedAtHead: current ? props(current).startedAtHead : view.head,
                    basedOnHead: view.head, requires: request.requires };
                const actorId = `shared:actor:${hash({ actor })}`, contextId = `shared:context:${hash({ contextId: request.contextId })}`;
                const relation = (predicate, dst, suffix = '', details = {}) => ({
                    ...fact(`shared:relation:${hash({ id, predicate, dst, suffix })}`, 'shared_relation', details), src: id, dst, predicate
                });
                const proposals = [fact(actorId, 'shared_actor', { actor }), fact(contextId, 'shared_context', { contextId: request.contextId }),
                    fact(id, 'shared_activity', value), fact(operationId, 'shared_operation', { fingerprint, activityId: id, protocol: participationProtocol }),
                    relation('started_by', actorId), relation('in_context', contextId),
                    ...request.requires.filter(r => r.version !== null).map(r => relation('used_version', r.elementId, operationId, { version: r.version, requestId: request.requestId }))];
                try {
                    const applied = await commit(this.store, proposals, actor, 'main', view.head, view);
                    const written = await this.store.rowsOfCommits([applied.commitId]);
                    const metadata = this.store.commitRow ? await this.store.commitRow(applied.commitId) :
                        (await this.store.commitRows()).find(r => r.commit_id === applied.commitId);
                    if (!metadata)
                        throw new OsgError('VERIFY_FAILED', 'Missing activity publication metadata');
                    const state = new Map(view.state), commits = new Map(view.commits);
                    applyDelta(state, written);
                    commits.set(applied.commitId, metadata);
                    this.cached = { head: applied.commitId, state, commits };
                    if (this.indexed?.view === view) {
                        for (const row of written) {
                            const old = view.state.get(row.element_id), next = state.get(row.element_id);
                            if (old?.kind === 'shared_activity')
                                this.indexed.contexts.get(props(old).contextId)?.delete(row.element_id);
                            if (next?.kind === 'shared_activity') {
                                const key = props(next).contextId;
                                if (!this.indexed.contexts.has(key))
                                    this.indexed.contexts.set(key, new Set());
                                this.indexed.contexts.get(key).add(row.element_id);
                            }
                        }
                        this.indexed.view = this.cached;
                    }
                    rememberCommittedView(this.store, this.cached);
                    return { head: applied.commitId, appliedHead: applied.commitId, activityId: id,
                        version: `${id}@${applied.commitId}`, idempotent: false };
                }
                catch (error) {
                    // Another process can publish the identical operation after our head read but
                    // before the adapter's append-only key check. Reload the durable request result.
                    const duplicate = error instanceof OsgError && error.code === 'INVALID_DELTA' && error.message === 'Duplicate or mutable row key';
                    if (!(error instanceof OsgError) || (error.code !== 'STALE_HEAD' && !duplicate))
                        throw error;
                }
            }
            throw new OsgError('STALE_HEAD', 'Activity contention retry budget exceeded');
        });
        this.queue = work.catch(() => { }).finally(() => { this.pending--; });
        return work;
    }
}

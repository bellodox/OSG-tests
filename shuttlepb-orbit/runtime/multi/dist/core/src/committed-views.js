// Only verified cold reads and acknowledged core publications populate this cache.
// It is scoped to one live storage handle, never persisted or used across handles.
// Callers must match the actual storage head before adopting a view.
const views = new WeakMap();
export function rememberCommittedView(store, view) {
    views.set(store, { head: view.head, state: new Map(view.state), commits: new Map(view.commits) });
}
export function committedView(store, head) {
    const view = views.get(store);
    return view?.head === head ? { head, state: new Map(view.state), commits: new Map(view.commits) } : undefined;
}

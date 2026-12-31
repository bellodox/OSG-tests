// Copyright 2026 Vlad Bellomorski
// SPDX-License-Identifier: Apache-2.0
export function blankRow(values) {
    return { element_id: null, kind: null, op: null, supersedes: null, status: null,
        src: null, dst: null, predicate: null, valid_from: null, valid_to: null, observed_at: null,
        extent: null, props: null, source_hash: null, content_hash: null, commit_id: null, branch: null,
        parents: null, delta_hash: null, actor: null, generation: null, committed_at: null,
        source_git_revision: null, head: null, ...values };
}
export class OsgError extends Error {
    code;
    details;
    constructor(code, message, details = {}) {
        super(message);
        this.code = code;
        this.details = details;
    }
}

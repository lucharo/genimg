// Tests for claim-expiry.mjs: node --test .github/scripts/claim-expiry.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { parseClaim, leaseEnd, run } from "./claim-expiry.mjs";

const at = (s) => new Date(s);

test("parseClaim reads the until in the claim formats people write", () => {
	assert.equal(parseClaim("looks good"), null);
	assert.deepEqual(parseClaim("taken by session fixer"), { until: null });
	const want = "2026-12-10T22:00:00.000Z";
	for (const body of [
		"taken by session fixer (01a2b3c4) until 2026-12-10T22:00:00Z",
		"Taken by session fixer (01a2b3c4) until 2026-12-10T22:00Z.",
		"taken by session fixer until `2026-12-10T22:00:00Z`",
		"taken by session fixer until 2026-12-10 22:00 UTC",
		"taken by session fixer until 2026-12-10T23:00:00+01:00",
		"taken by session fixer until 2026-12-10T23:00+0100",
	]) assert.equal(parseClaim(body).until?.toISOString(), want, body);
	assert.deepEqual(parseClaim("taken by session fixer until tomorrow"), { until: null });
	assert.deepEqual(parseClaim("taken by @fixer"), { until: null });
	assert.equal(parseClaim("Is this taken by anyone?"), null);
	assert.equal(parseClaim("taken by surprise"), null);
});

test("leaseEnd: the newest claim's until, else its time plus the lease", () => {
	const claims = [
		{ at: at("2026-12-01T00:00:00Z"), body: "taken by session a until 2026-12-01T06:00:00Z" },
		{ at: at("2026-12-02T00:00:00Z"), body: "taken by session b until 2026-12-02T03:00:00Z" },
	];
	assert.equal(leaseEnd({ claims }).toISOString(), "2026-12-02T03:00:00.000Z");
	assert.equal(leaseEnd({ claims: [{ at: at("2026-12-02T00:00:00Z"), body: "taken by session c" }] }).toISOString(),
		"2026-12-03T00:00:00.000Z");
	assert.equal(leaseEnd({ claims: [{ at: at("2026-12-02T00:00:00Z"), body: "taken by session c" }], leaseHours: 2 })
		.toISOString(), "2026-12-02T02:00:00.000Z");
});

test("leaseEnd: a label alone gets the lease from when it was added; a label put back after the claim ran out restarts it", () => {
	assert.equal(leaseEnd({ labeledAt: at("2026-12-02T10:00:00Z") }).toISOString(), "2026-12-03T10:00:00.000Z");
	assert.equal(leaseEnd({}), null);
	const claims = [{ at: at("2026-12-01T00:00:00Z"), body: "taken by session a until 2026-12-01T06:00:00Z" }];
	assert.equal(leaseEnd({ claims, labeledAt: at("2026-12-05T00:00:00Z") }).toISOString(), "2026-12-06T00:00:00.000Z");
	// the label added seconds after a short claim does not stretch it
	assert.equal(leaseEnd({ claims, labeledAt: at("2026-12-01T00:00:05Z") }).toISOString(), "2026-12-01T06:00:00.000Z");
	// a claim comment written after the label is the claim, even with a time already past
	assert.equal(leaseEnd({ claims, labeledAt: at("2026-11-30T23:59:00Z") }).toISOString(), "2026-12-01T06:00:00.000Z");
	assert.equal(leaseEnd({ claims: [{ at: at("2026-12-05T00:00:01Z"), body: "taken by session a until 2026-12-01T06:00:00Z" }],
		labeledAt: at("2026-12-05T00:00:00Z") }).toISOString(), "2026-12-01T06:00:00.000Z");
});

test("leaseEnd: claims made before the label was last taken off belong to an earlier claim", () => {
	const claims = [{ at: at("2026-12-01T00:00:00Z"), body: "taken by session a until 2026-12-02T00:00:00Z" }];
	// released at 06:00, label put back alone at 12:00: a fresh lease from 12:00, not the old claim's end
	assert.equal(leaseEnd({ claims, labeledAt: at("2026-12-01T12:00:00Z"), releasedAt: at("2026-12-01T06:00:00Z") }).toISOString(),
		"2026-12-02T12:00:00.000Z");
	const again = [...claims, { at: at("2026-12-01T12:00:01Z"), body: "taken by session b until 2026-12-01T18:00:00Z" }];
	assert.equal(leaseEnd({ claims: again, labeledAt: at("2026-12-01T12:00:00Z"), releasedAt: at("2026-12-01T06:00:00Z") }).toISOString(),
		"2026-12-01T18:00:00.000Z");
});

test("leaseEnd: a push to a linked pull request after the claim renews the lease; one before it does not", () => {
	const claims = [{ at: at("2026-12-01T00:00:00Z"), body: "taken by session a until 2026-12-01T06:00:00Z" }];
	assert.equal(leaseEnd({ claims, pushes: [at("2026-12-01T20:00:00Z")] }).toISOString(), "2026-12-02T20:00:00.000Z");
	assert.equal(leaseEnd({ claims, pushes: [at("2026-11-30T23:00:00Z")] }).toISOString(), "2026-12-01T06:00:00.000Z");
});

/** A fake GitHub REST API: routes is { "METHOD /path": body | Error(status) | () => body }; every call is recorded. */
function fakeApi(routes) {
	const calls = [];
	const fetchImpl = async (url, init) => {
		const m = url.match(/[?&]per_page=\d+&page=(\d+)$/);
		const path = url.replace("https://api.github.com", "").replace(/[?&]per_page=\d+&page=\d+$/, "");
		const key = m && m[1] !== "1" ? `${init.method} ${path} page=${m[1]}` : `${init.method} ${path}`;
		calls.push({ key, body: init.body ? JSON.parse(init.body) : undefined });
		let r = routes[key];
		if (typeof r === "function") r = r();
		if (r === undefined) return { ok: false, status: 404, json: async () => ({}) };
		if (r instanceof Error) return { ok: false, status: Number(r.message) || 500, json: async () => ({}) };
		return { ok: true, status: 200, json: async () => r };
	};
	return { calls, fetchImpl };
}

const R = "o/r";
const LIST = `GET /repos/${R}/issues?state=open&labels=claimed`;
const comment = (created_at, body) => ({ event: "commented", created_at, body });
const labeled = (created_at, event = "labeled") => ({ event, created_at, label: { name: "claimed" } });
const xref = (number, full = R) => ({ event: "cross-referenced", source: { issue: { number, pull_request: {}, repository: { full_name: full } } } });
const pr = (ref, full = R) => ({ head: { sha: `sha-${ref}`, ref, repo: { full_name: full } } });
const activity = (ref) => `GET /repos/${R}/activity?ref=${encodeURIComponent(`refs/heads/${ref}`)}`;
const writes = (calls) => calls.filter((c) => !c.key.startsWith("GET")).map((c) => c.key);
const quiet = () => {};

test("run frees a lapsed claim (notice first, then the label), keeps a live one, and ignores pull requests", async () => {
	const { calls, fetchImpl } = fakeApi({
		[LIST]: [{ number: 1 }, { number: 2 }, { number: 9, pull_request: {} }],
		[`GET /repos/${R}/issues/1/timeline`]: [labeled("2026-12-01T00:00:00Z"), comment("2026-12-01T00:00:01Z", "taken by session a (01a2b3c4) until 2026-12-01T06:00:00Z")],
		[`GET /repos/${R}/issues/2/timeline`]: [labeled("2026-12-02T00:00:00Z"), comment("2026-12-02T00:00:01Z", "taken by session b until 2026-12-03T00:00:00Z")],
		[`POST /repos/${R}/issues/1/comments`]: {},
		[`DELETE /repos/${R}/issues/1/labels/claimed`]: [],
	});
	const r = await run({ repo: R, token: "t", now: at("2026-12-02T12:00:00Z"), fetchImpl, log: quiet });
	assert.deepEqual(r, { freed: [1], live: [2], errors: [] });
	assert.deepEqual(writes(calls), [`POST /repos/${R}/issues/1/comments`, `DELETE /repos/${R}/issues/1/labels/claimed`]);
	assert.equal(calls.find((c) => c.key.startsWith("POST")).body.body, "claim expired; free to pick up (the lease ended 2026-12-01T06:00:00Z).");
	assert.ok(!calls.some((c) => c.key.includes("/issues/9/")));
});

test("a push renews the lease from when it was pushed, read from the repository's push records", async () => {
	const { calls, fetchImpl } = fakeApi({
		[LIST]: [{ number: 3 }],
		[`GET /repos/${R}/issues/3/timeline`]: [labeled("2026-12-01T00:00:00Z"), comment("2026-12-01T00:00:01Z", "taken by session c until 2026-12-01T06:00:00Z"), xref(40)],
		[`GET /repos/${R}/pulls/40`]: pr("fix/x"),
		// the commit was made before the claim; the push came after it
		[activity("fix/x")]: [{ activity_type: "push", timestamp: "2026-12-02T01:00:00Z" }, { activity_type: "pr_merge", timestamp: "2026-12-02T05:00:00Z" }],
		[`GET /repos/${R}/commits/sha-fix/x`]: { commit: { committer: { date: "2026-11-30T00:00:00Z" } } },
	});
	const r = await run({ repo: R, token: "t", now: at("2026-12-02T12:00:00Z"), fetchImpl, log: (l) => assert.match(l, /#3: claimed until 2026-12-03T01:00:00/) });
	assert.deepEqual(r, { freed: [], live: [3], errors: [] });
	assert.deepEqual(writes(calls), []);
});

test("a closed pull request counts as pushed when it closed: later pushes to a reused branch name do not renew the claim", async () => {
	const lines = [];
	await run({ repo: R, token: "t", now: at("2026-12-02T12:00:00Z"), dryRun: true, log: (l) => lines.push(l), fetchImpl: fakeApi({
		[LIST]: [{ number: 3 }],
		[`GET /repos/${R}/issues/3/timeline`]: [labeled("2026-12-01T00:00:00Z"), comment("2026-12-01T00:00:01Z", "taken by session c until 2026-12-01T06:00:00Z"), xref(40)],
		[`GET /repos/${R}/pulls/40`]: { ...pr("fix/x"), closed_at: "2026-12-01T02:00:00Z" },
		[activity("fix/x")]: [{ activity_type: "push", timestamp: "2026-12-02T01:00:00Z" }, { activity_type: "push", timestamp: "2026-12-01T01:00:00Z" }],
	}).fetchImpl });
	assert.deepEqual(lines, ["#3: would free (lease ended 2026-12-02T02:00:00Z)"]);
});

test("a fork's push records are read from the fork; with none to read, the head commit's date counts unless it is still ahead", async () => {
	const tl = [labeled("2026-12-01T00:00:00Z"), comment("2026-12-01T00:00:01Z", "taken by session c until 2026-12-01T06:00:00Z"), xref(40)];
	const now = at("2026-12-02T12:00:00Z");
	const lines = [];
	const log = (l) => lines.push(l);
	const base = { [LIST]: [{ number: 3 }], [`GET /repos/${R}/issues/3/timeline`]: tl };
	const forkActivity = `GET /repos/someone/fork/activity?ref=${encodeURIComponent("refs/heads/fix/x")}`;
	await run({ repo: R, token: "t", now, log, fetchImpl: fakeApi({ ...base, [`GET /repos/${R}/pulls/40`]: pr("fix/x"), [activity("fix/x")]: new Error("403"),
		[`GET /repos/${R}/commits/sha-fix/x`]: { commit: { committer: { date: "2026-12-02T02:00:00Z" } } } }).fetchImpl });
	await run({ repo: R, token: "t", now, log, fetchImpl: fakeApi({ ...base, [`GET /repos/${R}/pulls/40`]: pr("fix/x", "someone/fork"),
		[forkActivity]: [{ activity_type: "force_push", timestamp: "2026-12-02T03:00:00Z" }] }).fetchImpl });
	await run({ repo: R, token: "t", clock: () => now, log, dryRun: true, fetchImpl: fakeApi({ ...base, [`GET /repos/${R}/pulls/40`]: pr("fix/x", "someone/fork"),
		[`GET /repos/${R}/commits/sha-fix/x`]: { commit: { committer: { date: "2026-12-03T00:00:00Z" } } } }).fetchImpl });
	// a commit made while this run was going is not "ahead": the clock is read again
	let t = now.getTime();
	await run({ repo: R, token: "t", clock: () => new Date((t += 60_000)), log, fetchImpl: fakeApi({ ...base, [`GET /repos/${R}/pulls/40`]: pr("fix/x", "someone/fork"),
		[`GET /repos/${R}/commits/sha-fix/x`]: { commit: { committer: { date: "2026-12-02T12:01:30Z" } } } }).fetchImpl });
	assert.deepEqual(lines, ["#3: claimed until 2026-12-03T02:00:00.000Z", "#3: claimed until 2026-12-03T03:00:00.000Z",
		"#3: would free (lease ended 2026-12-01T06:00:00Z)", "#3: claimed until 2026-12-03T12:01:30.000Z"]);
});

test("timeline order settles ties: of two claims in one second the later counts, and a release in the same second as the label still ends the old claim", async () => {
	const lines = [];
	await run({ repo: R, token: "t", now: at("2026-12-02T12:00:00Z"), log: (l) => lines.push(l), fetchImpl: fakeApi({
		[LIST]: [{ number: 1 }, { number: 2 }],
		[`GET /repos/${R}/issues/1/timeline`]: [labeled("2026-12-02T00:00:00Z"), comment("2026-12-02T00:00:01Z", "taken by session a until 2026-12-02T01:00:00Z"),
			comment("2026-12-02T00:00:01Z", "taken by session a until 2026-12-04T00:00:00Z")],
		[`GET /repos/${R}/issues/2/timeline`]: [labeled("2026-12-02T00:00:00Z"), comment("2026-12-02T00:00:01Z", "taken by session a until 2026-12-02T18:00:00Z"),
			labeled("2026-12-02T10:00:00Z", "unlabeled"), labeled("2026-12-02T10:00:00Z")],
	}).fetchImpl });
	assert.deepEqual(lines, ["#1: claimed until 2026-12-04T00:00:00.000Z", "#2: claimed until 2026-12-03T10:00:00.000Z"]);
});

test("a pull request linked by hand, which leaves no reference to follow, keeps a lapsed claim", async () => {
	const { calls, fetchImpl } = fakeApi({
		[LIST]: [{ number: 1 }],
		[`GET /repos/${R}/issues/1/timeline`]: [labeled("2026-12-01T00:00:00Z"), comment("2026-12-01T00:00:01Z", "taken by session a until 2026-12-01T06:00:00Z"), { event: "connected", created_at: "2026-12-01T01:00:00Z" }],
	});
	const r = await run({ repo: R, token: "t", now: at("2026-12-02T12:00:00Z"), fetchImpl, log: quiet });
	assert.deepEqual(r, { freed: [], live: [1], errors: [] });
	assert.deepEqual(writes(calls), []);
});

test("a claim renewed between the first read and freeing it is kept", async () => {
	let reads = 0;
	const { calls, fetchImpl } = fakeApi({
		[LIST]: [{ number: 1 }],
		[`GET /repos/${R}/issues/1/timeline`]: () => (++reads === 1
			? [comment("2026-12-01T00:00:00Z", "taken by session a until 2026-12-01T06:00:00Z")]
			: [comment("2026-12-01T00:00:00Z", "taken by session a until 2026-12-05T06:00:00Z")]),
	});
	const r = await run({ repo: R, token: "t", now: at("2026-12-02T12:00:00Z"), fetchImpl, log: quiet });
	assert.deepEqual(r, { freed: [], live: [1], errors: [] });
	assert.deepEqual(writes(calls), []);
});

test("when removing the label failed after the notice, the next run removes it without a second notice", async () => {
	const tl = [labeled("2026-12-01T00:00:00Z"), comment("2026-12-01T00:00:01Z", "taken by session a until 2026-12-01T06:00:00Z")];
	const first = fakeApi({ [LIST]: [{ number: 1 }], [`GET /repos/${R}/issues/1/timeline`]: tl, [`POST /repos/${R}/issues/1/comments`]: {},
		[`DELETE /repos/${R}/issues/1/labels/claimed`]: new Error("502") });
	assert.deepEqual(await run({ repo: R, token: "t", now: at("2026-12-02T00:00:00Z"), fetchImpl: first.fetchImpl, log: quiet }), { freed: [], live: [], errors: [1] });
	const second = fakeApi({ [LIST]: [{ number: 1 }], [`GET /repos/${R}/issues/1/timeline`]: [...tl, comment("2026-12-02T00:00:00Z", "claim expired; free to pick up (the lease ended 2026-12-01T06:00:00Z).")],
		[`DELETE /repos/${R}/issues/1/labels/claimed`]: [] });
	assert.deepEqual(await run({ repo: R, token: "t", now: at("2026-12-02T02:00:00Z"), fetchImpl: second.fetchImpl, log: quiet }), { freed: [1], live: [], errors: [] });
	assert.deepEqual(writes(second.calls), [`DELETE /repos/${R}/issues/1/labels/claimed`]);
});

test("every page of the timeline is read: a renewal on a later page keeps the claim", async () => {
	const { calls, fetchImpl } = fakeApi({
		[LIST]: [{ number: 1 }],
		[`GET /repos/${R}/issues/1/timeline`]: [labeled("2026-12-01T00:00:00Z"), comment("2026-12-01T00:00:01Z", "taken by session a until 2026-12-01T06:00:00Z")],
		[`GET /repos/${R}/issues/1/timeline page=2`]: [comment("2026-12-02T00:00:00Z", "taken by session a until 2026-12-04T00:00:00Z")],
	});
	const r = await run({ repo: R, token: "t", now: at("2026-12-02T12:00:00Z"), fetchImpl, log: quiet, pageSize: 2 });
	assert.deepEqual(r, { freed: [], live: [1], errors: [] });
	assert.ok(calls.some((c) => c.key.endsWith("page=2")));
	assert.deepEqual(writes(calls), []);
});

test("run in dry-run mode writes nothing", async () => {
	const { calls, fetchImpl } = fakeApi({
		[LIST]: [{ number: 1 }],
		[`GET /repos/${R}/issues/1/timeline`]: [comment("2026-12-01T00:00:00Z", "taken by session a until 2026-12-01T06:00:00Z")],
	});
	const r = await run({ repo: R, token: "t", dryRun: true, now: at("2026-12-02T00:00:00Z"), fetchImpl, log: quiet });
	assert.deepEqual(r.freed, [1]);
	assert.deepEqual(writes(calls), []);
});

test("a failed read keeps the claim: the timeline, a same-repo pull request, or another repo's that fails for any reason but 403/404", async () => {
	const lapsed = (n, ...more) => [comment("2026-12-01T00:00:00Z", "taken by session a until 2026-12-01T06:00:00Z"), ...more];
	const lines = [];
	const { calls, fetchImpl } = fakeApi({
		[LIST]: [{ number: 1 }, { number: 2 }, { number: 3 }, { number: 4 }],
		[`GET /repos/${R}/issues/1/timeline`]: new Error("500"),
		[`GET /repos/${R}/issues/2/timeline`]: lapsed(2, xref(40)),
		[`GET /repos/${R}/pulls/40`]: new Error("500"),
		[`GET /repos/${R}/issues/3/timeline`]: lapsed(3, xref(41, "o/other")),
		[`GET /repos/o/other/pulls/41`]: new Error("502"),
		[`GET /repos/${R}/issues/4/timeline`]: lapsed(4, xref(42, "o/hidden")),
		[`POST /repos/${R}/issues/4/comments`]: {},
		[`DELETE /repos/${R}/issues/4/labels/claimed`]: [],
	});
	const r = await run({ repo: R, token: "t", now: at("2026-12-09T00:00:00Z"), fetchImpl, log: (l) => lines.push(l) });
	assert.deepEqual(r, { freed: [4], live: [], errors: [1, 2, 3] });
	assert.ok(lines.includes("#4: skipped o/hidden#42 (GET /repos/o/hidden/pulls/42: HTTP 404)"), lines.join("\n"));
	assert.deepEqual(writes(calls), [`POST /repos/${R}/issues/4/comments`, `DELETE /repos/${R}/issues/4/labels/claimed`]);
});

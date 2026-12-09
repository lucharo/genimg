#!/usr/bin/env node
// claim-expiry: frees GitHub issues whose claim has lapsed, so someone else can pick them up.
//
// A claim is the `claimed` label plus a comment:
//   taken by session <name> (<id>) until <ISO-8601 UTC time>
// The newest such comment since the label was last put on sets the lease, and editing its "until" moves it. Any push to
// a pull request linked to the issue renews the lease to that push plus CLAIM_LEASE_HOURS. A claim comment without an
// "until", or a label with no claim comment, gets CLAIM_LEASE_HOURS from when it was made. Once the lease has passed,
// this comments "claim expired; free to pick up" and removes the label. Releasing a claim early is removing the label
// by hand, with a comment.
//
// The same file sits in every repository that uses claims: change them all together.
//
// Environment: GITHUB_TOKEN, GITHUB_REPOSITORY (owner/repo), CLAIM_LABEL (default "claimed"), CLAIM_LEASE_HOURS
// (default 24), DRY_RUN=1 to report without changing anything, GITHUB_API_URL. REST only, no GraphQL.
import { pathToFileURL } from "node:url";
import { appendFileSync } from "node:fs";

const HOUR = 3600_000;
const CLAIM = /\btaken by\s+(?:session\s+[\w.-]|@[\w.-])/i;
const UNTIL = /\buntil\s+`?(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)\s*(Z|UTC|[+-]\d{2}:?\d{2})`?/i;
const EXPIRED = "claim expired; free to pick up";
const PUSHES = new Set(["push", "force_push", "branch_creation"]);

/** The claim a comment makes: null when it makes none, else { until } (a Date, or null when it names no time). */
export function parseClaim(body) {
	if (!CLAIM.test(body ?? "")) return null;
	const m = String(body).match(UNTIL);
	if (!m) return { until: null };
	const zone = /^(z|utc)$/i.test(m[3]) ? "Z" : m[3].replace(/^([+-]\d{2})(\d{2})$/, "$1:$2");
	const t = Date.parse(`${m[1]}T${m[2]}${zone}`);
	return { until: Number.isFinite(t) ? new Date(t) : null };
}

/**
 * When a claim's lease ends, or null when nothing says when it began.
 * claims: [{ at: Date, body }] (claim comments, any order); labeledAt: the label's newest `labeled` event; releasedAt:
 * the newest `unlabeled` event before it (claims before a release belong to an earlier claim); pushes: Dates of pushes
 * to linked pull requests.
 */
export function leaseEnd({ claims = [], labeledAt = null, releasedAt = null, pushes = [], leaseHours = 24 }) {
	const lease = leaseHours * HOUR;
	// newest first; at the same second, the one later in the timeline (i)
	const newest = claims.filter((c) => !releasedAt || c.at > releasedAt).sort((a, b) => b.at - a.at || (b.i ?? 0) - (a.i ?? 0))[0];
	let start = null;
	let end = null;
	if (newest) {
		start = newest.at;
		end = parseClaim(newest.body)?.until ?? new Date(newest.at.getTime() + lease);
	}
	if (labeledAt && (!newest || (labeledAt > newest.at && labeledAt > end))) {
		// no claim comment, or the label went on after the last claim had already run out
		start = labeledAt;
		end = new Date(labeledAt.getTime() + lease);
	}
	if (!end) return null;
	for (const p of pushes) if (p >= start && p.getTime() + lease > end.getTime()) end = new Date(p.getTime() + lease);
	return end;
}

function api({ token, apiUrl, fetchImpl }) {
	return async (method, path, body) => {
		const res = await fetchImpl(`${apiUrl}${path}`, {
			method,
			headers: {
				accept: "application/vnd.github+json",
				authorization: `Bearer ${token}`,
				"x-github-api-version": "2022-11-28",
				...(body ? { "content-type": "application/json" } : {}),
			},
			body: body ? JSON.stringify(body) : undefined,
		});
		if (!res.ok) throw Object.assign(new Error(`${method} ${path}: HTTP ${res.status}`), { status: res.status });
		return res.status === 204 ? null : res.json();
	};
}

async function pages(call, path, max = Infinity, size = 100) {
	const out = [];
	for (let page = 1; page <= max; page++) {
		const batch = await call("GET", `${path}${path.includes("?") ? "&" : "?"}per_page=${size}&page=${page}`);
		out.push(...batch);
		if (batch.length < size) break;
	}
	return out;
}

const unreadable = (err) => err?.status === 403 || err?.status === 404;

/**
 * When a linked pull request was pushed. Open: its branch's newest push records (in its own repository, a fork's
 * included), else its head commit's date. Closed: when it closed, the latest any push to it can be (pushes to a reused
 * branch name afterwards are other work).
 */
async function pushTimes(call, full, number, clock) {
	const pr = await call("GET", `/repos/${full}/pulls/${number}`);
	if (pr.closed_at) return [new Date(pr.closed_at)];
	const head = pr.head?.repo?.full_name; // the fork's, for a pull request from a fork
	if (head) {
		try {
			const acts = await pages(call, `/repos/${head}/activity?ref=${encodeURIComponent(`refs/heads/${pr.head.ref}`)}`, 1);
			const times = acts.filter((a) => PUSHES.has(a.activity_type)).map((a) => new Date(a.timestamp));
			if (times.length) return times;
		} catch (err) {
			if (!unreadable(err)) throw err;
		}
	}
	// no push record to read: the head commit's date, and none at all for a date still ahead (it would renew forever)
	const commit = await call("GET", `/repos/${full}/commits/${pr.head.sha}`);
	const t = new Date(commit.commit.committer.date);
	return t > clock() ? [] : [t]; // the clock read now, so a commit made during this run still counts
}

/** Reads one issue's claim: { end, noticed } (noticed: the expiry comment is already posted for this claim). */
async function evaluate({ call, repo, n, label, leaseHours, clock, pageSize, log }) {
	const timeline = (await pages(call, `/repos/${repo}/issues/${n}/timeline`, Infinity, pageSize)).map((e, i) => ({ ...e, i }));
	const at = (e) => new Date(e.created_at);
	const ofLabel = timeline.filter((e) => (e.event === "labeled" || e.event === "unlabeled") && e.label?.name === label);
	const lastOn = ofLabel.filter((e) => e.event === "labeled").at(-1);
	const labeledAt = lastOn ? at(lastOn) : null;
	// claims before the label was last taken off belong to an earlier claim (timeline order, not timestamps, which tie)
	const release = ofLabel.filter((e) => e.event === "unlabeled" && (!lastOn || e.i < lastOn.i)).at(-1);
	const claims = timeline.filter((e) => e.event === "commented" && (!release || e.i > release.i) && parseClaim(e.body))
		.map((e) => ({ at: at(e), i: e.i, body: e.body }));
	// a pull request linked by hand (the Development box) leaves no reference this can follow
	const handLinked = timeline.filter((e) => e.event === "connected").length > timeline.filter((e) => e.event === "disconnected").length;
	const pushes = [];
	const linked = new Set();
	for (const e of timeline) {
		const src = e.event === "cross-referenced" ? e.source?.issue : null;
		const full = src?.repository?.full_name;
		if (!src?.pull_request || !full || linked.has(`${full}#${src.number}`)) continue;
		linked.add(`${full}#${src.number}`);
		try {
			pushes.push(...(await pushTimes(call, full, src.number, clock)));
		} catch (err) {
			// a pull request in another repository this token cannot see says nothing either way; any other failure is an error
			if (full.toLowerCase() === repo.toLowerCase() || !unreadable(err)) throw err;
			log(`#${n}: skipped ${full}#${src.number} (${err.message})`);
		}
	}
	const end = leaseEnd({ claims, labeledAt, pushes, leaseHours });
	const since = Math.max(labeledAt?.getTime() ?? 0, ...claims.map((c) => c.at.getTime()));
	const noticed = timeline.some((e) => e.event === "commented" && String(e.body ?? "").startsWith(EXPIRED) && at(e).getTime() > since);
	return { end, noticed, handLinked };
}

/** Frees the lapsed claims in one repository. Returns { freed, live, errors } (issue numbers). */
export async function run({
	repo, token, label = "claimed", leaseHours = 24, dryRun = false, clock = () => new Date(), now = clock(),
	apiUrl = "https://api.github.com", fetchImpl = fetch, log = console.log, pageSize = 100,
}) {
	const call = api({ token, apiUrl, fetchImpl });
	const result = { freed: [], live: [], errors: [] };
	const issues = (await pages(call, `/repos/${repo}/issues?state=open&labels=${encodeURIComponent(label)}`))
		.filter((i) => !i.pull_request);
	for (const issue of issues) {
		const n = issue.number;
		const args = { call, repo, n, label, leaseHours, clock, pageSize, log };
		try {
			let { end, noticed, handLinked } = await evaluate(args);
			if (end && end <= now && !dryRun) ({ end, noticed, handLinked } = await evaluate(args)); // read again right before freeing it
			if (!end) {
				log(`#${n}: no claim comment or label event found; left alone`);
				result.live.push(n);
				continue;
			}
			if (end <= now && handLinked) {
				log(`#${n}: lease ended ${end.toISOString()}, but a pull request linked by hand may be renewing it; left alone`);
				result.live.push(n);
				continue;
			}
			if (end > now) {
				log(`#${n}: claimed until ${end.toISOString()}`);
				result.live.push(n);
				continue;
			}
			const ended = end.toISOString().replace(/\.\d+Z$/, "Z");
			if (dryRun) {
				log(`#${n}: would free (lease ended ${ended})`);
			} else {
				// the notice first: if removing the label then fails, the next run removes it without a second notice
				if (!noticed) await call("POST", `/repos/${repo}/issues/${n}/comments`, { body: `${EXPIRED} (the lease ended ${ended}).` });
				await call("DELETE", `/repos/${repo}/issues/${n}/labels/${encodeURIComponent(label)}`);
				log(`#${n}: freed (lease ended ${ended})`);
			}
			result.freed.push(n);
		} catch (err) {
			// a failed read is not a reading: keep the claim and say so
			log(`#${n}: error, left alone: ${err.message}`);
			result.errors.push(n);
		}
	}
	return result;
}

async function main() {
	const env = process.env;
	if (!env.GITHUB_TOKEN || !env.GITHUB_REPOSITORY) {
		console.error("claim-expiry: GITHUB_TOKEN and GITHUB_REPOSITORY are required");
		process.exit(2);
	}
	const leaseHours = Number(env.CLAIM_LEASE_HOURS || 24);
	if (!(leaseHours > 0)) {
		console.error(`claim-expiry: CLAIM_LEASE_HOURS must be a positive number, not ${env.CLAIM_LEASE_HOURS}`);
		process.exit(2);
	}
	const r = await run({
		repo: env.GITHUB_REPOSITORY, token: env.GITHUB_TOKEN, label: env.CLAIM_LABEL || "claimed", leaseHours,
		dryRun: env.DRY_RUN === "1" || env.DRY_RUN === "true", apiUrl: env.GITHUB_API_URL || "https://api.github.com",
	});
	const line = `${env.DRY_RUN ? "Dry run: " : ""}${r.freed.length} freed, ${r.live.length} still claimed, ${r.errors.length} errors`;
	console.log(line);
	if (env.GITHUB_STEP_SUMMARY) appendFileSync(env.GITHUB_STEP_SUMMARY, `${line}\n`);
	if (r.errors.length) process.exit(1);
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) await main();

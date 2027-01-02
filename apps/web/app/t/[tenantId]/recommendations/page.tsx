"use client";

import { SignInButton } from "@clerk/nextjs";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { useApi } from "../../../useApi";
import { Owner } from "../role";
import { CAUSES } from "../causes";
import { FindingLine, type Finding } from "../FindingLine";
import {
  METRICS,
  Result,
  TestLine,
  range,
  type Effect,
  type Measured,
  type Test,
  type Verdict,
} from "../Result";

type Figure = { is: string; shown: string; basis: string };
type Step = {
  step: string;
  is: string;
  state: string;
  recent: [number, number];
  before: [number, number];
};
type Diagnosis = {
  id: string;
  week: string;
  status: string;
  error: string | null;
  code_cause: string | null;
  cause: string | null;
  content: {
    currency: string;
    code_why: string;
    path: Step[];
    figures: Record<string, Figure>;
    explanation?: string;
  } | null;
};
type Recommendation = {
  id: string;
  action: string;
  allowed: boolean | null;
  answer: string | null;
  content: {
    cause: string;
    target: { name: string } | null;
    budgets: { name: string; before: number; after: number }[];
    stopped_by: string[];
    needs_client: boolean;
    proposal: string | null;
    summary: string;
    why: string;
    evidence: { kind: string; id: string; shows: string }[];
    findings: Record<string, Finding>;
    expected_effect: Effect;
    confidence: string;
    risk: string;
    undo: string;
  };
};
type Earlier = {
  id: string;
  created_at: string;
  summary: string;
  allowed: boolean | null;
  answer: string | null;
  verdict: Verdict | null;
  result: Measured | null;
  expected: Effect;
};
type Done = {
  by: string | null;
  stopped: string[] | null;
  changes: {
    name: string;
    status: string;
    error: string | null;
    before: number | null;
    after: number | null;
  }[];
  new_ads: {
    status: string;
    error: string | null;
    offer: string;
    questions: { label: string }[] | null;
    replaces: number;
    ads: {
      id: string;
      content: {
        headline: string;
        primary_text: string;
        description: string;
        round?: { field: string; was: string; now: string; why: string };
      };
    }[];
  } | null;
  test: Test | null;
};
type Questions = {
  available: { key: string; label: string; required: boolean }[];
  chosen: string[];
};
type Data = {
  mode: "supervised" | "autopilot" | null; // null: a trial, nothing is carried out
  real: boolean; // carried out on a real ad account
  done: Record<string, Done>;
  offers: string[];
  last: Diagnosis | null;
  seen: Diagnosis | null;
  recommendations: Recommendation[];
  earlier: Earlier[];
};

const ACTIONS: Record<string, string> = {
  pause: "Pause an ad",
  scale: "Raise a budget",
  cut: "Lower a budget",
  move_budget: "Move budget",
  refresh_creative: "Make new ads",
  change_offer: "Change the offer",
  change_form: "Change the form",
  ask_higher_cap: "Raise your spending limit",
  fix_tracking: "Fix tracking",
  fix_follow_up: "Answer leads sooner",
  review_sales_calls: "Review sales calls",
  wait: "Wait",
};
const STOPS: Record<string, string> = {
  learning: "Meta is still learning how to show this campaign",
  "data:too_little": "there is too little data on it",
  "data:no_target": "you have no target cost per lead",
  "ads:too_few_left": "too few ads would be left running",
  "quality:fell": "fewer of its leads are a good fit",
  "rules:cut": "our automatic rules want to lower this budget",
  "capacity:full":
    "it would bring more customers than you said you can take on",
  "step:too_large": "the change is bigger than your limits allow at once",
  "step:cooldown": "this budget was changed not long ago",
  "cap:daily": "it could go over your daily limit",
  "cap:weekly": "it could go over your weekly limit",
  "cap:monthly": "it could go over your monthly limit",
  kill_switch: "automation is stopped",
  "unavailable:mandate": "you have not signed spending limits",
  "mandate:out_of_date": "your spending limits are out of date",
  "mandate:offer": "your limits do not include this offer",
  "mandate:location": "your limits do not include this location",
  "spend:stale": "our spending figures are out of date",
  "account:restricted": "Meta has restricted your ad account",
  "account:inactive": "your ad account is not active",
  "account:warming_up": "your account was connected only days ago",
  "account:currency_differs": "your ad account uses another currency",
  "account:queue_stopped": "changes are on hold after errors at Meta",
  "mandate:version": "you signed new limits since",
  "writes:daily_limit": "today's number of changes is used up",
  "mode:shadow": "recommendations are only a trial for your account",
  "mode:approval_required":
    "it needs a new approval, because something changed since yours",
  "advice:done": "this was already approved",
  "advice:old": "it is out of date. Look at your account again",
  "target:gone": "that ad or campaign is not running any more",
  "budget:changed": "the budget was changed since",
  "campaign:not_ours":
    "we did not make a campaign that is running, so we cannot add ads to it",
  "ads:under_way": "new ads for this campaign are already on their way",
  "ads:too_many": "this campaign already has many ads",
  "ads:recent": "new ads were made less than two weeks ago",
  "test:running": "a test is running in this campaign. Wait for its result",
  "test:too_small":
    "your budget could not show a difference within a month, so there is no point in a test",
  "offer:same": "your ads already show that offer",
  "form:same": "your form already asks those questions",
};
const why = (codes: string) =>
  codes
    .split(/[;,] /)
    .map((s) => STOPS[s] ?? s)
    .join("; ");
const CARRIED_OUT = [
  "pause",
  "scale",
  "cut",
  "move_budget",
  "refresh_creative",
  "change_offer",
  "change_form",
];
const CHANGE: Record<string, string> = {
  approved: "on its way",
  applied: "done",
  blocked: "stopped",
  stale: "left alone",
  failed: "failed",
  expired: "dropped",
};
const NEW_ADS: Record<string, string> = {
  writing: "We are writing your new ads.",
  waiting: "Your new ads are ready. Nothing runs until you say so.",
  approved: "Your new ads are on their way.",
  replacing: "Your new ads are in. The old ones stop once enough new ones run.",
  live: "Your new ads are running.",
  rejected: "You did not want these ads.",
  blocked: "Your new ads were stopped",
  failed: "Your new ads did not work out",
};

const ANSWERS: Record<string, string> = {
  agree: "you agreed",
  disagree: "you disagreed",
};
const percent = ([got, of]: [number, number]) =>
  of
    ? `${((100 * got) / of).toFixed(got / of < 0.1 ? 2 : 0)}% (${got} of ${of})`
    : "none yet";

/** What became of an approved recommendation. */
function Outcome({
  done,
  money,
}: {
  done?: Done;
  money: (minor: number) => string;
}) {
  if (!done) return null;
  const ads = done.new_ads;
  return (
    <>
      {done.stopped && (
        <p>Autopilot left this alone: {why(done.stopped.join("; "))}.</p>
      )}
      {done.changes.length > 0 && (
        <ul>
          {done.changes.map((c, i) => (
            <li key={i}>
              {c.name}:{" "}
              {c.after === null
                ? "pause"
                : `${money(c.before ?? 0)} to ${money(c.after)} a day`}
              , {CHANGE[c.status] ?? c.status}
              {c.error && ` (${why(c.error)})`}
            </li>
          ))}
        </ul>
      )}
      {ads && (
        <>
          <p>
            {NEW_ADS[ads.status]}
            {ads.error && `: ${why(ads.error)}.`}
          </p>
          {ads.questions && (
            <p>
              The form asks: {ads.questions.map((q) => q.label).join(" · ")}
            </p>
          )}
          {ads.ads.length > 0 && (
            <ul>
              {ads.ads.map((a) => (
                <li key={a.id}>
                  <strong>{a.content.headline}</strong> {a.content.primary_text}{" "}
                  <em>{a.content.description}</em>
                  {a.content.round && (
                    <p>
                      Changed only the {a.content.round.field}, from “
                      {a.content.round.was}” to “{a.content.round.now}”.{" "}
                      {a.content.round.why}
                    </p>
                  )}
                </li>
              ))}
            </ul>
          )}
        </>
      )}
      {done.test && (
        <p>
          <TestLine test={done.test} money={money} />
        </p>
      )}
    </>
  );
}

export default function RecommendationsPage() {
  const { tenantId } = useParams<{ tenantId: string }>();
  const { isLoaded, isSignedIn, call } = useApi();
  const base = `tenants/${encodeURIComponent(tenantId)}/recommendations`;
  const [data, setData] = useState<Data | null>(null);
  const [form, setForm] = useState<Questions | null>(null);
  const [message, setMessage] = useState("");

  const run = useCallback(
    async (work?: () => Promise<unknown>, done = "") => {
      if (work) setMessage("");
      try {
        await work?.();
        const found = await call<Data>(base);
        setData(found);
        if (
          found.mode &&
          found.recommendations.some((r) => r.action === "change_form")
        ) {
          setForm(
            await call<Questions>(
              `tenants/${encodeURIComponent(tenantId)}/meta-ads/lead-questions`,
            ),
          );
        }
        if (done) setMessage(done);
      } catch (e) {
        const said = (e as Error).message;
        setMessage(
          why(said) === said ? said : `This was not done: ${why(said)}.`,
        );
        window.scrollTo({ top: 0 }); // the message is up there
      }
    },
    [base, call, tenantId],
  );

  useEffect(() => {
    if (isSignedIn) void run();
  }, [isSignedIn, run]);

  const busy = ["requested", "working"].includes(data?.last?.status ?? "");
  const moving = Object.values(data?.done ?? {}).some(
    (d) =>
      ["writing", "approved", "replacing"].includes(d.new_ads?.status ?? "") ||
      d.changes.some((c) => c.status === "approved"),
  );
  useEffect(() => {
    if (!busy && !moving) return;
    const timer = setInterval(() => void run(), 15_000);
    return () => clearInterval(timer);
  }, [busy, moving, run]);

  if (!isLoaded) return <p>Loading…</p>;
  if (!isSignedIn) return <SignInButton />;
  if (!data) return message ? <p role="alert">{message}</p> : <p>Loading…</p>;

  const { seen, last } = data;
  const facts = seen?.content;
  const money = (minor: number) =>
    (minor / 100).toLocaleString(undefined, {
      style: "currency",
      currency: facts?.currency ?? "USD",
    });
  const say = (r: Recommendation, agree: boolean) =>
    void run(
      () => call(`${base}/${r.id}/answer`, "POST", { agree }),
      "Thanks, noted. Nothing was changed.",
    );

  const approve = (r: Recommendation, event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const given = new FormData(event.currentTarget);
    const body = {
      offer: r.action === "change_offer" ? given.get("offer") : null,
      questions: r.action === "change_form" ? given.getAll("question") : null,
      test: given.has("test"),
    };
    void run(() => call(`${base}/${r.id}/approve`, "POST", body), "Approved.");
  };

  const publish = (id: string) => (
    <>
      See their pictures on the{" "}
      <Link href={`/t/${tenantId}/ads`}>Ads page</Link>, then{" "}
      <Owner>
        <button
          onClick={() =>
            void run(() => call(`${base}/${id}/publish`, "POST"), "Approved.")
          }
        >
          Run these ads
        </button>
      </Owner>
    </>
  );
  const left = data.earlier.filter(
    (e) => data.done[e.id]?.new_ads?.status === "waiting",
  );

  return (
    <main>
      <h1>Recommendations</h1>
      {data.mode ? (
        <p role="note">
          {data.real
            ? "This is a real ad account: what is carried out here spends real money."
            : "Your ad account is a simulated one, so no real ad or money is involved."}{" "}
          {data.mode === "autopilot"
            ? "Autopilot carries out what fits your limits, and once you have launched ads yourself Claude also lets new ads out. A new offer or another form always waits for you."
            : "Nothing is carried out until you approve it."}{" "}
          Your automatic rules can always stop or lower what is done here.
        </p>
      ) : (
        <p role="note">
          This is a trial. Nothing on this page changes your ads, budgets or
          settings, whatever you answer. Your automatic rules keep working as
          before.
        </p>
      )}
      {message && <p role="status">{message}</p>}
      {busy && (
        <p role="status">
          Looking at your account. This can take a few minutes.
        </p>
      )}
      {last?.status === "failed" && (
        <p role="alert">The last look was not finished: {last.error}.</p>
      )}

      {left.length > 0 && (
        <section aria-label="Ads that wait for you">
          <h2>Ads that wait for you</h2>
          {left.map((e) => (
            <div key={e.id}>
              <p>{e.summary}</p>
              <Outcome done={data.done[e.id]} money={money} />
              <p>
                {publish(e.id)}{" "}
                <Owner>
                  <button
                    onClick={() =>
                      void run(
                        () =>
                          call(`${base}/${e.id}/answer`, "POST", {
                            agree: false,
                          }),
                        "Noted. They will not run.",
                      )
                    }
                  >
                    Not for us
                  </button>
                </Owner>
              </p>
            </div>
          ))}
        </section>
      )}

      {seen && facts ? (
        <>
          <h2>
            What we see, week of{" "}
            {new Date(`${seen.week}T00:00:00`).toLocaleDateString()}
          </h2>
          <p>
            <strong>{CAUSES[seen.cause ?? seen.code_cause ?? ""]}.</strong>{" "}
            {facts.explanation ?? facts.code_why}
          </p>
          {seen.cause && seen.code_cause && seen.cause !== seen.code_cause && (
            <p>
              Our simple check of the figures says something else:{" "}
              {CAUSES[seen.code_cause]}. {facts.code_why}
            </p>
          )}
          <table>
            <caption>From seeing an ad to buying</caption>
            <thead>
              <tr>
                <th>Step</th>
                <th>Now</th>
                <th>Before</th>
                <th>Our check</th>
              </tr>
            </thead>
            <tbody>
              {facts.path.map((s) => (
                <tr key={s.step}>
                  <td>{s.is}</td>
                  <td>{percent(s.recent)}</td>
                  <td>{percent(s.before)}</td>
                  <td>{s.state}</td>
                </tr>
              ))}
            </tbody>
          </table>

          <h2>What we would do</h2>
          {data.recommendations.length === 0 && (
            <p>Nothing to recommend from this look.</p>
          )}
          {data.recommendations.map(({ content: c, ...r }) => (
            <section key={r.id} aria-label={c.summary}>
              <h3>
                {ACTIONS[r.action]}
                {c.target && `: ${c.target.name}`}
              </h3>
              <p>{c.summary}</p>
              <dl>
                {c.budgets.length > 0 && (
                  <>
                    <dt>Daily budget</dt>
                    {c.budgets.map((b) => (
                      <dd key={b.name}>
                        {b.name}: {money(b.before)} to {money(b.after)}
                      </dd>
                    ))}
                  </>
                )}
                {c.proposal && (
                  <>
                    <dt>The idea</dt>
                    <dd>{c.proposal}</dd>
                  </>
                )}
                <dt>Why</dt>
                <dd>{c.why}</dd>
                <dt>Evidence</dt>
                <dd>
                  <ul>
                    {c.evidence.map((e, i) => {
                      const f = c.findings[e.id];
                      const figure = facts.figures[e.id];
                      return (
                        <li key={i}>
                          {e.shows}{" "}
                          {e.kind === "finding" && f && (
                            <FindingLine finding={f} />
                          )}
                          {e.kind === "metric" && figure && (
                            <>
                              [{figure.is}: {figure.shown},{" "}
                              <em>{figure.basis}</em>]
                            </>
                          )}
                        </li>
                      );
                    })}
                  </ul>
                </dd>
                <dt>What should happen</dt>
                <dd>
                  {r.action === "wait"
                    ? `Look again in ${c.expected_effect.check_after_days} days.`
                    : `${METRICS[c.expected_effect.metric]}: ` +
                      `${range(c.expected_effect.low_pct, c.expected_effect.high_pct)}, checked ` +
                      `after ${c.expected_effect.check_after_days} days. This is a guess, not a promise.`}
                </dd>
                <dt>How sure</dt>
                <dd>{c.confidence}</dd>
                <dt>Risk</dt>
                <dd>{c.risk}</dd>
                <dt>To undo it</dt>
                <dd>{c.undo}</dd>
                {(r.allowed !== null || c.needs_client) && (
                  <dt>Safety checks</dt>
                )}
                {r.allowed === true && <dd>It fits your limits.</dd>}
                {r.allowed === false && (
                  <dd>
                    It would be stopped:{" "}
                    {c.stopped_by.map((s) => STOPS[s] ?? s).join("; ")}.
                  </dd>
                )}
                {c.needs_client && (
                  <dd>This would always need your approval.</dd>
                )}
              </dl>
              <Outcome done={data.done[r.id]} money={money} />
              {data.done[r.id]?.new_ads?.status === "waiting" && (
                <p>{publish(r.id)}</p>
              )}
              {data.mode &&
                !data.done[r.id]?.by &&
                CARRIED_OUT.includes(r.action) && (
                  <Owner>
                    <form onSubmit={(e) => approve({ content: c, ...r }, e)}>
                      {r.action === "change_offer" && data.offers.length > 0 && (
                        <label>
                          New offer{" "}
                          <select name="offer" required defaultValue="">
                            <option value="" disabled>
                              Choose one you signed for
                            </option>
                            {data.offers.map((o) => (
                              <option key={o}>{o}</option>
                            ))}
                          </select>
                        </label>
                      )}
                      {r.action === "change_offer" &&
                        data.offers.length === 0 && (
                          <p>
                            A new offer needs your signature first. Add it to your{" "}
                            <Link href={`/t/${tenantId}/limits`}>limits</Link>.
                          </p>
                        )}
                      {r.action === "change_form" && form && (
                        <fieldset>
                          <legend>The form asks (up to three)</legend>
                          {form.available.map((q) => (
                            <label key={q.key}>
                              <input
                                type="checkbox"
                                name="question"
                                value={q.key}
                                defaultChecked={form.chosen.includes(q.key)}
                              />{" "}
                              {q.label}
                              {q.required && " (needed to score leads)"}
                            </label>
                          ))}
                        </fieldset>
                      )}
                      {["change_offer", "change_form"].includes(r.action) && (
                        <>
                          <p>
                            The ads running now are paused once the new ones run.
                          </p>
                          <label>
                            <input type="checkbox" name="test" /> Test it first:
                            keep both on, then pause the side that loses. Without
                            a clear winner, the new ads are paused.
                          </label>
                        </>
                      )}
                      {r.action !== "change_form" && c.proposal && (
                        <p>
                          We write the ads first, from your AI budget. You see
                          them before they run.
                          {r.action === "refresh_creative" &&
                            " If your budget is large enough, we test them beside the ads you have and pause the side that loses."}
                        </p>
                      )}
                      <button
                        disabled={
                          r.action === "change_offer" && data.offers.length === 0
                        }
                      >
                        Approve
                      </button>
                    </form>
                  </Owner>
                )}
              {data.mode && r.action === "ask_higher_cap" && (
                <p>
                  Only you can raise it, on the{" "}
                  <Link href={`/t/${tenantId}/limits`}>Limits page</Link>.
                </p>
              )}
              <p>
                {!(data.mode && CARRIED_OUT.includes(r.action)) && (
                  <Owner>
                    <button
                      aria-pressed={r.answer === "agree"}
                      onClick={() => say({ content: c, ...r }, true)}
                    >
                      Good idea
                    </button>
                  </Owner>
                )}{" "}
                {(!data.done[r.id]?.by ||
                  ["writing", "waiting"].includes(
                    data.done[r.id]?.new_ads?.status ?? "",
                  )) && (
                  <Owner>
                    <button
                      aria-pressed={r.answer === "disagree"}
                      onClick={() => say({ content: c, ...r }, false)}
                    >
                      Not for us
                    </button>
                  </Owner>
                )}{" "}
                {r.answer && `Noted: ${ANSWERS[r.answer]}.`}
              </p>
            </section>
          ))}
        </>
      ) : (
        !busy && (
          <p>We have not looked at your account yet. We do it once a week.</p>
        )
      )}

      <h2>Look again</h2>
      <p>
        We look once a week by ourselves. Looking again uses part of this
        month&apos;s AI budget.
      </p>
      <Owner>
        <button
          disabled={busy}
          onClick={() => void run(() => call(base, "POST"))}
        >
          Look at my account now
        </button>
      </Owner>

      {data.earlier.length > 0 && (
        <>
          <h2>Earlier recommendations</h2>
          <ul>
            {data.earlier.map((e) => (
              <li key={e.id}>
                {new Date(e.created_at).toLocaleDateString()}: {e.summary}
                {e.allowed === false && " (would have been stopped)"}
                {e.answer && ` (${ANSWERS[e.answer]})`}{" "}
                {e.verdict && e.result && (
                  <Result
                    verdict={e.verdict}
                    result={e.result}
                    expected={e.expected}
                  />
                )}
              </li>
            ))}
          </ul>
        </>
      )}
    </main>
  );
}

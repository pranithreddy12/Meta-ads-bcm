export type Effect = { metric: string; low_pct: number; high_pct: number; check_after_days: number };
export type Verdict = "better" | "worse" | "unclear";
export type Measured = {
  metric: string;
  change_pct: number | null;
  expected: "as_expected" | "more" | "less" | "opposite" | null;
  why: string | null;
  days: number;
  test?: boolean;
};
export type Test = {
  id: string;
  recommendation_id: string;
  hypothesis: string;
  change: "message" | "offer" | "form";
  measure: string;
  budget: number;
  max_days: number;
  status: "planned" | "running" | "done";
  started_on: string | null;
  ended_on: string | null;
  winner: "new" | "old" | "none" | null;
  result: (Measured & { spent: number; paused: "old" | "new" | null }) | null;
  campaign: string;
};

export const METRICS: Record<string, string> = {
  cost_per_lead: "Cost per lead",
  cost_per_qualified: "Cost per good lead",
  qualified_leads: "Good leads",
  click_rate: "People who click",
  form_rate: "Clicks that become leads",
  qualified_rate: "Leads who are a good fit",
  booked_rate: "Good leads who book",
  won_rate: "Booked leads who buy",
};
const CHANGED = { message: "New wording", offer: "Another offer", form: "Another form" };
const VERDICTS = { better: "Better", worse: "Worse", unclear: "Unclear" };
const UNCLEAR: Record<string, string> = {
  chance: "the difference is small enough to be luck, or there were too few leads",
  something_else: "something else changed at the same time, so nobody can say what did it",
  quality: "one side had cheaper leads and the other had better ones",
};
const AGAINST = {
  as_expected: "as we expected",
  more: "more than we expected",
  less: "less than we expected",
  opposite: "the opposite of what we expected",
};
const signed = (n: number) => `${n > 0 ? "+" : ""}${n}%`;
export const range = (low: number, high: number) =>
  low === high ? signed(low) : `${signed(low)} to ${signed(high)}`;
/** A plain date from our side, without a time zone moving it. */
export const day = (iso: string, plus = 0) => {
  const d = new Date(`${iso.slice(0, 10)}T00:00:00`);
  d.setDate(d.getDate() + plus);
  return d.toLocaleDateString();
};

/** What was promised beside what came of it. */
export function Result({ verdict, result: r, expected }: { verdict: Verdict; result: Measured; expected?: Effect }) {
  return (
    <>
      <strong>{VERDICTS[verdict]}.</strong> {METRICS[r.metric]}:{" "}
      {r.change_pct === null ? "no figure to compare" : signed(r.change_pct)}{" "}
      {r.test ? "against the old ads, side by side" : `in the ${r.days} days after, against the ${r.days} before`}.{" "}
      {verdict === "unclear" && r.why && `We cannot tell: ${UNCLEAR[r.why] ?? r.why}. `}
      {expected?.metric === r.metric && `We expected ${range(expected.low_pct, expected.high_pct)}`}
      {expected?.metric === r.metric && (r.expected && verdict !== "unclear" ? `: this was ${AGAINST[r.expected]}. ` : ". ")}
    </>
  );
}

/** A test of new ads: its rules, fixed before it began, and how it stands. */
export function TestLine({ test: t, money }: { test: Test; money: (minor: number) => string }) {
  return (
    <>
      <strong>{CHANGED[t.change]}, tested beside the ads that run now.</strong> {t.hypothesis}{" "}
      We compare: {METRICS[t.measure]?.toLowerCase()}.{" "}
      {t.status !== "done" &&
        `It ends when one side clearly wins, when the new ads have spent about ${money(t.budget)} of ` +
          `the campaign's own budget, or after ${t.max_days} days. The side that loses is paused. ` +
          (t.change === "message" ? "" : "Without a winner, the new ads are paused. ")}
      {t.status === "planned" && "It starts when the new ads run."}
      {t.status === "running" && t.started_on && `Started ${day(t.started_on)}, ends by ${day(t.started_on, t.max_days)}.`}
      {t.status === "done" && t.result && t.ended_on && (
        <>
          Ended {day(t.ended_on)}:{" "}
          {{ new: "the new ads won", old: "the old ads won", none: "no clear winner" }[t.winner ?? "none"]}.{" "}
          {t.result.change_pct !== null &&
            `The new ads' ${METRICS[t.measure]?.toLowerCase()} was ${signed(t.result.change_pct)} against the old. `}
          {t.winner === "none" && t.result.why && `We cannot tell: ${UNCLEAR[t.result.why] ?? t.result.why}. `}
          {t.result.paused && `We paused the ${t.result.paused} ads. `}
          {!t.result.paused && t.winner !== "none" && "Nothing was paused, so that enough ads keep running. "}
        </>
      )}
    </>
  );
}

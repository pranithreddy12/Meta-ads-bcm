export type Finding = {
  competitor: string | null;
  statement: string;
  kind: string;
  source: string;
  seen_on: string;
};

/** What was found on the web or by a person, with its source. The words are a stranger's. */
export function FindingLine({ finding: f }: { finding: Finding }) {
  return (
    <>
      {f.competitor && `${f.competitor}: `}{f.statement} <em>({f.kind})</em>. Source:{" "}
      {/^https?:\/\//i.test(f.source) ? (
        <a href={f.source} target="_blank" rel="noopener noreferrer nofollow">
          {f.source.split("/")[2]}
        </a>
      ) : (
        f.source
      )}
      , {new Date(`${f.seen_on}T00:00:00`).toLocaleDateString()}.
    </>
  );
}

import { legal } from "../legal";

export const dynamic = "force-dynamic";

// Every statement here must stay true of the code; see docs/APP_REVIEW.md.
export default function Privacy() {
  const { name, email } = legal();
  return (
    <main>
      <h1>Privacy policy</h1>
      <p>
        Autopilot is run by {name}. It manages lead ads on Facebook and Instagram for business
        clients. Contact: <a href={`mailto:${email}`}>{email}</a>.
      </p>
      <h2>What we collect</h2>
      <ul>
        <li>From our clients: their sign-in account, business details, claims, logo, spending limits and billing records.</li>
        <li>From Meta, with the client&apos;s permission: an access token, ad account and Page ids, campaigns, ads and their results.</li>
        <li>From people who send a client&apos;s lead form: the answers they gave, such as name, email, phone and consent.</li>
      </ul>
      <h2>Why</h2>
      <p>
        To create and manage the client&apos;s ads, report results, and send the lead the
        follow-up they agreed to. We hold leads for the client, who decides how they are used.
        We do not sell data or use one client&apos;s data for another.
      </p>
      <h2>Who else receives it</h2>
      <ul>
        <li>Meta: the ads we create, and how far a lead got (by Meta&apos;s lead id), to measure ad quality.</li>
        <li>Our AI provider: the client&apos;s business text and ad wording. Lead details are not sent to it.</li>
        <li>Our hosting, sign-in and email providers, to run the service.</li>
      </ul>
      <h2>Keeping and deleting</h2>
      <p>
        Data is kept while the client uses the service. Access tokens are stored encrypted. See
        {" "}<a href="/data-deletion">how to delete your data</a>. Every follow-up email has an
        unsubscribe link.
      </p>
    </main>
  );
}

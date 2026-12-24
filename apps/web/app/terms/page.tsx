import { legal } from "../legal";

export const dynamic = "force-dynamic";

export default function Terms() {
  const { name, email } = legal();
  return (
    <main>
      <h1>Terms of service</h1>
      <p>Autopilot is run by {name}. Contact: <a href={`mailto:${email}`}>{email}</a>.</p>
      <ul>
        <li>You give us permission to manage ads in your ad account within the spending limits you sign.</li>
        <li>You pay Meta for ad spend directly. Our fees are separate and shown before you subscribe.</li>
        <li>You are responsible for your claims being true and for having the right to contact your leads.</li>
        <li>You can stop all automation at any time with &quot;Pause everything&quot;.</li>
        <li>We cannot promise any number of leads or sales, and Meta may reject ads or restrict accounts.</li>
        <li>You must also follow Meta&apos;s advertising policies and terms.</li>
      </ul>
    </main>
  );
}

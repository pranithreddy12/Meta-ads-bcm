import { legal } from "../legal";

export const dynamic = "force-dynamic";

export default function DataDeletion() {
  const { name, email } = legal();
  return (
    <main>
      <h1>Deleting your data</h1>
      <p>
        Email <a href={`mailto:${email}`}>{email}</a>. {name} completes requests within 30 days.
      </p>
      <ul>
        <li>Clients: ask us to delete your business. This removes its token, ads data, leads and files.</li>
        <li>If you filled in a lead form: tell us the email you used, or ask the business that advertised.</li>
        <li>
          If you logged in with Facebook: you can also remove the app in Facebook under Settings,
          Apps and Websites, and send a deletion request from there.
        </li>
      </ul>
    </main>
  );
}

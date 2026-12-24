export type Dialogs = {
  prompt: (text: string) => string | null;
  confirm: (text: string) => boolean;
};
type Body = { confirm_name: string; ads_checked: boolean };

export async function removeBusiness(
  name: string,
  dialogs: Dialogs,
  send: (body: Body) => Promise<unknown>,
): Promise<void> {
  const typed = dialogs.prompt(`This deletes ${name} and all its data. Type its name to confirm.`);
  if (!typed) return;
  if (!dialogs.confirm(`Delete ${name}? We pause their ads first. This cannot be undone.`)) return;
  try {
    await send({ confirm_name: typed, ads_checked: false });
  } catch (e) {
    const why = (e as Error).message;
    if (!why.includes("Ads Manager")) throw e;
    const checked = dialogs.confirm(
      `${why}.\nPress OK only if you have looked in Ads Manager and nothing of ours is running.`,
    );
    if (checked) await send({ confirm_name: typed, ads_checked: true });
  }
}

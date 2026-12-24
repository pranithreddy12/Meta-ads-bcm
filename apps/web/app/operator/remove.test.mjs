import assert from "node:assert/strict";
import { test } from "node:test";
import { removeBusiness } from "./remove.ts";

async function press(answers, send = async () => {}) {
  const sent = [];
  await removeBusiness(
    "Mine",
    { prompt: () => "Mine", confirm: () => answers.shift() ?? false },
    async (body) => {
      sent.push(body.ads_checked);
      await send(body);
    },
  );
  return sent;
}

const unconfirmed = async (body) => {
  if (!body.ads_checked) throw new Error("could not confirm the ads are paused; see Ads Manager");
};

test("Cancel deletes nothing", async () => {
  assert.deepEqual(await press([false]), []);
});

test("OK always tries to pause first", async () => {
  assert.deepEqual(await press([true]), [false]);
});

test("skipping the pause takes a second OK after Meta could not confirm", async () => {
  assert.deepEqual(await press([true, false], unconfirmed), [false]);
  assert.deepEqual(await press([true, true], unconfirmed), [false, true]);
});

test("any other refusal is not offered an override", async () => {
  const refused = async () => {
    throw new Error("name does not match");
  };
  await assert.rejects(press([true, true], refused), /name/);
});

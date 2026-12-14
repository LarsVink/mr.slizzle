import * as BackgroundTask from 'expo-background-task';
import * as TaskManager from 'expo-task-manager';
import Phone, { type PhoneApp } from '../modules/phone';
import { reportScrolling, saveScreenTime } from './api';
import { read, write } from './storage';

/**
 * A nudge after scrolling for a while. The phone looks now and then how long the chosen apps have been
 * open in a row. Which apps those are stays here; the server only hears the number of minutes, and decides
 * whether a nudge makes sense.
 */

const TASK = 'screen-time';
const KEY = 'screen-time';
const LAST = 'screen-time-last';
const EVERY = 10; // in minutes; Android may take longer
const NOT_AGAIN = 60 * 60_000;

export const waits = [20, 30, 45, 60];
export type ScreenTime = { on: boolean; after: number; apps: string[] };

export const hasScreenTime = Phone !== null;
export const openUsageSettings = () => Phone?.openUsageSettings();

async function load(): Promise<ScreenTime | null> {
  try {
    return JSON.parse((await read(KEY)) ?? 'null') as ScreenTime | null;
  } catch {
    return null;
  }
}

async function check(): Promise<void> {
  const mine = await load();
  if (!Phone || !mine?.on) return;
  const minutes = await Phone.minutesInARow(mine.apps);
  if (minutes < mine.after || Date.now() - Number((await read(LAST)) ?? 0) < NOT_AGAIN) return;
  if (await reportScrolling(minutes)) await write(LAST, String(Date.now()));
}

if (Phone) {
  TaskManager.defineTask(TASK, async () => {
    await check().catch(() => {}); // without a connection, the next time is soon enough
    return BackgroundTask.BackgroundTaskResult.Success;
  });
}

async function keepWatching(on: boolean): Promise<void> {
  const watching = await TaskManager.isTaskRegisteredAsync(TASK);
  if (on && !watching) await BackgroundTask.registerTaskAsync(TASK, { minimumInterval: EVERY });
  if (!on && watching) await BackgroundTask.unregisterTaskAsync(TASK);
}

/** The choices, whether the phone allows it, and the apps to choose from. */
export async function getScreenTime(): Promise<{ mine: ScreenTime; allowed: boolean; apps: PhoneApp[] }> {
  if (!Phone) return { mine: { on: false, after: 30, apps: [] }, allowed: false, apps: [] };
  const [saved, allowed, apps] = await Promise.all([load(), Phone.usageAllowed(), Phone.usedApps()]);
  return { mine: saved ?? { on: false, after: 30, apps: apps.filter((app) => app.endless).map((app) => app.id) }, allowed, apps };
}

/** The server comes first: when it can't be reached, nothing changes. */
export async function setScreenTime(mine: ScreenTime): Promise<void> {
  await saveScreenTime(mine.on);
  await write(KEY, JSON.stringify(mine));
  await keepWatching(mine.on);
}

/** At the start of the app: the permission can have been taken away in the phone's settings. */
export async function syncScreenTime(): Promise<void> {
  if (!Phone) return;
  const on = !!(await load())?.on && (await Phone.usageAllowed());
  await keepWatching(on);
  await saveScreenTime(on);
}

/** When someone signs out. */
export async function clearScreenTime(): Promise<void> {
  if (!Phone) return;
  await keepWatching(false);
  await write(KEY, null);
  await write(LAST, null);
}

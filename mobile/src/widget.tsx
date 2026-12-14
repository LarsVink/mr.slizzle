import { AppState, Platform } from 'react-native';
import { getWidgetInfo, registerWidgetTaskHandler, requestPinWidget, requestWidgetUpdate } from 'react-native-android-widget';
import Phone from '../modules/phone';
import { changeTask, getTasks, isConnected, NotConnected, watchTasks, type Task } from './api';
import { read, write } from './storage';
import { TaskWidget, type Shown } from './TaskWidget';

/**
 * The widget on the home screen: the first task with a ring to check it off, and his face to start talking.
 * Android wakes this file for a tap or every half hour, also when the app is closed.
 */

const NAME = 'Today'; // also in app.config.ts
const KEY = 'widget';
const KEEP = 8; // more tasks than this never fit
const SETTLE = 900; // show the check mark for a moment before the next task takes its place

export const hasWidget = Platform.OS === 'android' && Phone !== null;
const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

/** What the widget showed last, for when the server can't be reached. */
let last: Shown | null = null;
async function remembered(): Promise<Shown | null> {
  if (last) return last;
  try {
    last = JSON.parse((await read(KEY)) ?? 'null') as Shown | null;
  } catch {
    last = null;
  }
  return last;
}

const checking = new Set<number>(); // checked off on the widget, but the server hasn't answered yet

async function draw(shown: Shown): Promise<void> {
  const now: Shown = shown.is === 'tasks' ? { ...shown, tasks: shown.tasks.map((task) => ({ ...task, done: checking.has(task.id) })) } : shown;
  await requestWidgetUpdate({ widgetName: NAME, renderWidget: (info) => <TaskWidget shown={now} info={info} /> });
  await wait(50); // the drawing itself starts just after that promise, and Android may stop us when we return
}

function fromTasks(tasks: Task[]): Shown {
  const open = tasks.filter((task) => !task.done).slice(0, KEEP);
  return open.length ? { is: 'tasks', tasks: open } : { is: tasks.length ? 'finished' : 'empty' };
}

async function show(list: Shown, note = ''): Promise<void> {
  const shown: Shown = (await isConnected()) ? list : { is: 'out' }; // someone can sign out while the server is answering
  if (JSON.stringify(shown) !== JSON.stringify(await remembered())) {
    last = shown;
    await write(KEY, shown.is === 'out' ? null : JSON.stringify(shown));
  }
  await draw(note && shown.is === 'tasks' ? { ...shown, note } : shown);
}

async function latest(): Promise<Shown> {
  if (!(await isConnected())) return { is: 'out' };
  try {
    return fromTasks((await getTasks()).tasks);
  } catch (error) {
    if (error instanceof NotConnected) return { is: 'out' };
    const before = await remembered();
    return before && before.is !== 'out' ? before : { is: 'lost' };
  }
}

// One by one, so two quick taps can't undo each other.
let line: Promise<unknown> = Promise.resolve();

async function checkOff(id: number): Promise<void> {
  checking.add(id);
  const before = await remembered();
  if (before) await draw(before);
  const mine = line.then(() => changeTask(id, 'done'));
  line = mine.catch(() => {});
  let next: Shown;
  let note = '';
  try {
    const [{ tasks }] = await Promise.all([mine, wait(SETTLE)]);
    next = fromTasks(tasks);
  } catch {
    next = await latest(); // also when it was already gone from the list
    if (next.is === 'tasks' && next.tasks.some((task) => task.id === id)) note = "That didn't get through. Try again.";
  }
  checking.delete(id);
  await show(next, note);
}

/** After anything that can have changed the list. Does nothing without a widget. */
export async function refreshWidget(): Promise<void> {
  if (!hasWidget || !(await getWidgetInfo(NAME)).length) return;
  await show(await latest());
}

/** When someone signs out: nothing of them stays on the home screen. */
export async function clearWidget(): Promise<void> {
  if (!hasWidget) return;
  await write(KEY, null);
  await show({ is: 'out' });
}

export const widgetAdded = async () => hasWidget && (await getWidgetInfo(NAME)).length > 0;
/** Asks the phone to put it on the home screen. False when this phone can't do that from an app. */
export const addWidget = () => requestPinWidget({ widgetName: NAME });

/** A tap on the widget: his face leads to `talk`, a task to `today`. Waits until the app is in front, or it can't listen. */
export function onWidgetTap(take: (where: 'talk' | 'today') => void): () => void {
  if (!Phone) return () => {};
  const phone = Phone;
  let later: { remove: () => void } | undefined;
  const look = () =>
    void phone
      .takeWidget()
      .then((where) => {
        if (where !== 'talk' && where !== 'today') return;
        later?.remove();
        if (AppState.currentState === 'active') return take(where);
        later = AppState.addEventListener('change', (next) => {
          if (next !== 'active') return;
          later?.remove();
          take(where);
        });
      })
      .catch(() => {});
  const sub = phone.addListener('onArrival', look);
  look();
  return () => {
    sub.remove();
    later?.remove();
  };
}

if (hasWidget) {
  registerWidgetTaskHandler(async ({ widgetAction, clickAction, clickActionData }) => {
    if (widgetAction === 'WIDGET_DELETED') return;
    if (widgetAction === 'WIDGET_CLICK') {
      if (clickAction === 'done') await checkOff(Number(clickActionData?.id));
      return;
    }
    const before = widgetAction === 'WIDGET_UPDATE' ? null : await remembered();
    if (before) await draw(before); // new or resized: don't keep anyone waiting for the server
    await show(await latest());
  });
  watchTasks((tasks) => {
    if (!checking.size) void show(fromTasks(tasks)).catch(() => {}); // checkOff draws for itself, a moment later
  });
}

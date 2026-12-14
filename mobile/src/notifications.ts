import * as Notifications from 'expo-notifications';
import * as TaskManager from 'expo-task-manager';
import { AppState, Platform } from 'react-native';
import { isConnected, savePushToken, sendMessage } from './api';
import { refreshWidget } from './widget';

/** Nudges from Mr. Slizzle, with buttons that answer him without opening the app. */

const TASK = 'answer-from-notification';
const CHANNEL = 'nudges';
// Answer buttons. A phone has to know them before the notification arrives, so these are fixed sets, the same
// as NOTIFICATION_SETS in the server's app/replies.py. Other options only show up in the chat.
const sets: Record<string, string[]> = {
  nudge: ['Done', 'Not yet', 'Later'],
  start: ['On it', 'Later', 'Not today'],
  partly: ['Done', 'Partly', 'Not done'],
  yesno: ['Yes', 'No'],
  yeslater: ['Yes', 'Not now'],
  mood: ['Good', 'So-so', 'Rough'],
  holding: ['Still going', 'It slipped'],
};
const answers = new Set(Object.values(sets).flat());
const supported = Platform.OS !== 'web';

// Android can report one tap twice: to the background task and to the open app.
const handled = new Set<string>();

async function answer(response: Notifications.NotificationResponse) {
  const text = response.actionIdentifier;
  if (!answers.has(text)) return; // an ordinary tap, which opens the chat (onTap below)
  const id = response.notification.request.identifier;
  const tap = `tap-${text}-${id}`.slice(-64);
  if (handled.has(tap)) return;
  handled.add(tap);
  await Notifications.dismissNotificationAsync(id).catch(() => {});
  if (!(await isConnected())) return;
  let reply: string;
  try {
    reply = (await sendMessage(text, tap)).text;
  } catch {
    reply = `Your "${text}" didn't reach me. Open the app to send it again.`;
  }
  if (AppState.currentState !== 'active') {
    await Notifications.scheduleNotificationAsync({
      content: { title: 'Mr. Slizzle', body: reply },
      trigger: Platform.OS === 'android' ? { channelId: CHANNEL } : null,
    });
  }
  await refreshWidget().catch(() => {}); // "Done" may have checked something off
}

if (supported) {
  TaskManager.defineTask<Notifications.NotificationTaskPayload>(TASK, async ({ data }) => {
    if (data && 'actionIdentifier' in data) await answer(data as unknown as Notifications.NotificationResponse);
  });
  Notifications.registerTaskAsync(TASK).catch(() => {});
  Notifications.setNotificationHandler({
    handleNotification: async () => {
      // With the chat open, the message simply shows up there.
      const show = AppState.currentState !== 'active';
      return { shouldShowBanner: show, shouldShowList: show, shouldPlaySound: show, shouldSetBadge: false };
    },
  });
}

export function listenForAnswers(onNews: () => void): () => void {
  if (!supported) return () => {};
  const subs = [
    Notifications.addNotificationResponseReceivedListener((response) => void answer(response).finally(onNews)),
    Notifications.addNotificationReceivedListener(onNews),
  ];
  return () => subs.forEach((s) => s.remove());
}

/** Calls `open` when a notification is tapped, also when that tap is what started the app. */
export function onTap(open: () => void): () => void {
  if (!supported) return () => {};
  const seen = new Set<string>();
  const use = (response: Notifications.NotificationResponse | null) => {
    if (response?.actionIdentifier !== Notifications.DEFAULT_ACTION_IDENTIFIER) return;
    // Android can report the tap that started the app here and to the listener.
    const id = `${response.notification.request.identifier}-${response.notification.date}`;
    if (seen.has(id)) return;
    seen.add(id);
    Notifications.clearLastNotificationResponse(); // or the next ordinary start would open the chat too
    open();
  };
  const sub = Notifications.addNotificationResponseReceivedListener(use);
  use(Notifications.getLastNotificationResponse());
  return () => sub.remove();
}

/** Returns whether nudges will arrive on this phone. Until Firebase is set up they keep coming through Telegram. */
export async function setUpNotifications(): Promise<boolean> {
  if (!supported) return false;
  if (Platform.OS === 'android') {
    await Notifications.setNotificationChannelAsync(CHANNEL, { name: 'Nudges', importance: Notifications.AndroidImportance.HIGH });
  }
  for (const [name, words] of Object.entries(sets)) {
    await Notifications.setNotificationCategoryAsync(
      name,
      words.map((word) => ({ identifier: word, buttonTitle: word, options: { opensAppToForeground: false } })),
    );
  }
  let token: string;
  try {
    token = String((await Notifications.getDevicePushTokenAsync()).data);
  } catch {
    return false; // built without Firebase, so there is nothing to ask permission for
  }
  if (!(await Notifications.requestPermissionsAsync()).granted) return false;
  await savePushToken(token);
  return true;
}

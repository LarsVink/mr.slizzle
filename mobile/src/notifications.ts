import * as Notifications from 'expo-notifications';
import * as TaskManager from 'expo-task-manager';
import { AppState, Platform } from 'react-native';
import { isConnected, savePushToken, sendMessage } from './api';

/** Nudges from Mr. Slizzle, with buttons that answer him without opening the app. */

const TASK = 'answer-from-notification';
const CHANNEL = 'nudges';
const answers: Record<string, string> = { done: 'Done', 'not-yet': 'Not yet', later: 'Later' };
const supported = Platform.OS !== 'web';

// Android can report one tap twice: to the background task and to the open app.
const handled = new Set<string>();

async function answer(response: Notifications.NotificationResponse) {
  const text = answers[response.actionIdentifier];
  if (!text) return; // an ordinary tap, which just opens the app
  const id = response.notification.request.identifier;
  const tap = `tap-${response.actionIdentifier}-${id}`.slice(-64);
  if (handled.has(tap)) return;
  handled.add(tap);
  await Notifications.dismissNotificationAsync(id).catch(() => {});
  if (!(await isConnected())) return;
  let reply: string;
  try {
    reply = await sendMessage(text, tap);
  } catch {
    reply = `Your "${text}" didn't reach me. Open the app to send it again.`;
  }
  if (AppState.currentState !== 'active') {
    await Notifications.scheduleNotificationAsync({
      content: { title: 'Mr. Slizzle', body: reply },
      trigger: Platform.OS === 'android' ? { channelId: CHANNEL } : null,
    });
  }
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

/** Returns whether nudges will arrive on this phone. Until Firebase is set up they keep coming through Telegram. */
export async function setUpNotifications(): Promise<boolean> {
  if (!supported) return false;
  if (Platform.OS === 'android') {
    await Notifications.setNotificationChannelAsync(CHANNEL, { name: 'Nudges', importance: Notifications.AndroidImportance.HIGH });
  }
  await Notifications.setNotificationCategoryAsync(
    'nudge',
    Object.entries(answers).map(([identifier, buttonTitle]) => ({ identifier, buttonTitle, options: { opensAppToForeground: false } })),
  );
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

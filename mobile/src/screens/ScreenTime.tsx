import { useCallback, useEffect, useRef, useState } from 'react';
import { AppState, Linking, StyleSheet, Text, View } from 'react-native';
import { NotConnected } from '../api';
import { getScreenTime, openUsageSettings, setScreenTime, waits, type ScreenTime as Choice } from '../screentime';
import { type } from '../theme';
import { BigButton, Page, Row } from '../ui';

const MOST = 14; // a longer list of apps is no longer a choice but a chore

/** Says what is looked at before the phone's own settings open, then lets them choose the apps and the moment. */
export function ScreenTime(p: { onBack: () => void; onDisconnected: () => void }) {
  const [data, setData] = useState<Awaited<ReturnType<typeof getScreenTime>> | null>(null);
  const [problem, setProblem] = useState('');
  const [stuck, setStuck] = useState(false);
  const asked = useRef(false); // sent to the phone's settings, to turn it on when they come back
  const chosen = useRef<Choice | null>(null); // what they ticked before going there
  const { onDisconnected } = p;

  const show = useCallback((next: Awaited<ReturnType<typeof getScreenTime>>) => {
    chosen.current = next.mine;
    setData(next);
  }, []);

  const save = useCallback(
    async (mine: Choice) => {
      setProblem('');
      try {
        await setScreenTime(mine);
        show({ ...(await getScreenTime()), mine });
      } catch (error) {
        if (error instanceof NotConnected) return onDisconnected();
        setProblem((error as Error).message);
      }
    },
    [onDisconnected, show],
  );

  const load = useCallback(async () => {
    const fresh = await getScreenTime();
    const mine = chosen.current ?? fresh.mine;
    show({ ...fresh, mine });
    if (fresh.allowed) setStuck(false);
    if (!asked.current) return;
    asked.current = false;
    if (!fresh.allowed) setStuck(true);
    else if (mine.apps.length) await save({ ...mine, on: true });
  }, [save, show]);

  useEffect(() => {
    const go = () => void load().catch(() => setProblem("I can't see your apps on this phone."));
    go();
    const state = AppState.addEventListener('change', (next) => next === 'active' && go());
    return () => state.remove();
  }, [load]);

  const mine = data?.mine;
  const running = !!mine?.on && !!data?.allowed;
  const turnOn = () => {
    if (!data || !mine) return;
    if (data.allowed) return void save({ ...mine, on: true });
    asked.current = true;
    void openUsageSettings();
  };
  const change = (next: Partial<Choice>) => {
    if (!data || !mine) return;
    const all = { ...mine, ...next };
    show({ ...data, mine: all });
    if (mine.on) void save(all);
  };

  return (
    <Page
      title="Screen time"
      onBack={p.onBack}
      footer={
        mine &&
        (running ? (
          <BigButton label="Turn off" quiet onPress={() => void save({ ...mine, on: false })} />
        ) : (
          <BigButton label="Turn on" onPress={turnOn} disabled={data.allowed && !mine.apps.length} />
        ))
      }
    >
      <View style={s.text}>
        <Text style={type.chat}>When you've been scrolling for a while and something is waiting on your list, I give you a nudge. Three times a day at most, and not in the evening.</Text>
        {!running && (
          <Text style={type.chat}>
            For that, Mr. Slizzle looks at how long you use the apps below, also when he is closed. Which apps you use stays on your phone. I only hear how many minutes.
          </Text>
        )}
        {stuck && (
          <Text style={type.label} accessibilityLiveRegion="polite">
            It isn't allowed yet. Switch it on for Mr. Slizzle there. Is the switch grey? Open the app info, tap the three dots at the top, choose "Allow restricted settings" and try again.
          </Text>
        )}
        {!!problem && (
          <Text style={type.label} accessibilityLiveRegion="polite">
            {problem}
          </Text>
        )}
      </View>
      {stuck && <Row title="Open the app info" onPress={() => void Linking.openSettings()} />}
      {mine && <Row title="Nudge me after about" value={`${mine.after} minutes`} onPress={() => change({ after: waits[(waits.indexOf(mine.after) + 1) % waits.length] })} />}
      {!!data?.apps.length && (
        <Text style={[type.small, s.group]} accessibilityRole="header">
          Apps that count
        </Text>
      )}
      {data && !data.apps.length && <Text style={[type.chat, s.text]}>None of the usual ones are on this phone. Tap "Turn on", and after that you can pick from what you use most.</Text>}
      {mine &&
        data?.apps.slice(0, MOST).map((app) => {
          const on = mine.apps.includes(app.id);
          return <Row key={app.id} title={app.name} checked={on} onPress={() => change({ apps: on ? mine.apps.filter((id) => id !== app.id) : [...mine.apps, app.id] })} />;
        })}
    </Page>
  );
}

const s = StyleSheet.create({
  text: { paddingHorizontal: 8, paddingBottom: 6, gap: 14 },
  group: { paddingHorizontal: 8, paddingTop: 10 },
});

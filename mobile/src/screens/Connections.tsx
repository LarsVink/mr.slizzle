import { useCallback, useEffect, useRef, useState } from 'react';
import { AppState, Linking, Platform, StyleSheet, Text } from 'react-native';
import { disconnectCalendar, getConnections, NotConnected, setTelegram, type Connections as Data } from '../api';
import { connectCalendar, finishCalendarConnection } from '../calendar';
import { dropPlace, placeStatus } from '../places';
import { getScreenTime, hasScreenTime } from '../screentime';
import { type } from '../theme';
import { BigButton, Page, Row } from '../ui';
import { addWidget, hasWidget, widgetAdded } from '../widget';

const calendarValue: Record<Data['calendar'], string> = { none: '', off: 'Connect', on: 'On', again: 'Connect again' };

/** Everything Mr. Slizzle works together with, and where to switch it on or off. */
export function Connections(p: {
  /** The address with which Google's page came back, if it just did. */
  calendar: string | null;
  onCalendar: () => void;
  onBack: () => void;
  onScreenTime: () => void;
  onDisconnected: () => void;
}) {
  const [data, setData] = useState<Data | null>(null);
  const [places, setPlaces] = useState<Awaited<ReturnType<typeof placeStatus>> | null>(null);
  const [screenTime, setScreenTime] = useState('');
  const [widget, setWidget] = useState<boolean | null>(null);
  const [sure, setSure] = useState<'calendar' | 'places' | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState('');
  const { onDisconnected, calendar: returned, onCalendar } = p;

  const line = useRef<Promise<unknown>>(Promise.resolve()); // one by one, so an older answer never overwrites a newer one
  const run = useCallback(
    async (job: () => Promise<Data | null | void>) => {
      setSure(null);
      setProblem('');
      setBusy(true);
      try {
        const mine = line.current.then(job);
        line.current = mine.catch(() => {});
        const now = await mine;
        if (now) setData(now);
      } catch (error) {
        if (error instanceof NotConnected) return onDisconnected();
        setProblem((error as Error).message);
      } finally {
        setBusy(false);
      }
    },
    [onDisconnected],
  );

  const load = useCallback(() => void run(getConnections), [run]);
  const look = useCallback(() => {
    void placeStatus().then(setPlaces).catch(() => {});
    void widgetAdded().then(setWidget).catch(() => {});
    void getScreenTime()
      .then(({ mine, allowed }) => setScreenTime(!mine.on ? 'Off' : allowed ? 'On' : 'Not allowed'))
      .catch(() => {});
  }, []);
  useEffect(() => {
    load();
    look();
    const state = AppState.addEventListener('change', (next) => next === 'active' && look()); // back from the phone's settings
    return () => state.remove();
  }, [load, look]);

  useEffect(() => {
    if (!returned) return;
    onCalendar();
    void run(() => finishCalendarConnection(returned));
  }, [onCalendar, returned, run]);

  const calendar = () => {
    if (busy || !data) return;
    if (data.calendar !== 'on') void run(connectCalendar);
    else if (sure === 'calendar') void run(disconnectCalendar);
    else setSure('calendar');
  };

  const forgetPlaces = () =>
    run(async () => {
      for (const one of places?.places ?? []) await dropPlace(one.id);
    }).then(look);
  const putWidget = () =>
    void addWidget()
      .catch(() => false)
      .then((asked) => asked || setProblem("Your phone doesn't let me do that. Hold a finger on your home screen, choose Widgets and find me there."));
  const pressPlaces = () => {
    if (!places?.allowed) void Linking.openSettings();
    else if (sure === 'places') void forgetPlaces();
    else setSure('places');
  };

  return (
    <Page title="Connections" onBack={p.onBack}>
      {!!problem && (
        <Text style={[type.chat, s.text]} accessibilityLiveRegion="polite">
          {problem}
        </Text>
      )}
      {!!problem && !data && <BigButton label="Try again" onPress={load} />}
      {data && data.calendar !== 'none' && (
        <Row
          title={sure === 'calendar' ? 'Tap again to disconnect' : 'Google Calendar'}
          detail={
            sure === 'calendar'
              ? 'Your calendar stays as it is. I just stop reading it.'
              : data.calendar === 'again'
                ? 'Google ended the connection.'
                : 'I plan around your appointments, and add something only after your yes.'
          }
          value={sure === 'calendar' ? '' : calendarValue[data.calendar]}
          onPress={calendar}
        />
      )}
      {hasWidget && widget !== null && (
        <Row title="Widget" detail="The first thing to do, on your home screen. Check it off there, or tap my face to talk." value={widget ? 'On' : 'Add'} onPress={widget ? undefined : putWidget} />
      )}
      {hasScreenTime && <Row title="Screen time" detail="A nudge when you've been scrolling for a while." value={screenTime} onPress={p.onScreenTime} />}
      {Platform.OS !== 'web' && places && (
        <Row
          title={sure === 'places' ? 'Tap again to stop noticing' : 'Places I notice'}
          detail={
            !places.places.length
              ? 'None yet. Tell me "this is my gym" in the chat.'
              : places.allowed
                ? places.places.map((one) => one.name).join(', ')
                : "Off: your phone doesn't allow location all the time."
          }
          onPress={places.places.length ? pressPlaces : undefined}
        />
      )}
      {hasScreenTime && <Row title="Sharing" detail="Tap Share on a message, page or picture in any app and choose Mr. Slizzle. I put it on your list." />}
      {data?.telegram && (
        <Row
          title="Telegram"
          detail={data.telegram === 'backup' ? "I nudge you there only when this phone can't be reached." : 'Every nudge comes there too.'}
          value={data.telegram === 'backup' ? 'Backup' : 'Always'}
          onPress={() => !busy && void run(() => setTelegram(data.telegram === 'backup' ? 'always' : 'backup'))}
        />
      )}
    </Page>
  );
}

const s = StyleSheet.create({ text: { paddingHorizontal: 8, paddingBottom: 6 } });

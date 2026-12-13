import { useCallback, useEffect, useState, type ReactNode } from 'react';
import { Linking, RefreshControl, ScrollView, StyleSheet, Text, View } from 'react-native';
import { deleteAccount, disconnect, getAccount, getTracking, NotConnected, PRIVACY, type Account, type Item, type Tracking as Data } from '../api';
import { setUpNotifications } from '../notifications';
import { color, type } from '../theme';
import { BigButton, IconButton, Row, type IconName } from '../ui';
import { getPause, getReadAloud, pauses, setPause, setReadAloud, type Pause } from '../voice';

const Page = (p: { title: string; onBack: () => void; right?: ReactNode; refresh?: { busy: boolean; run: () => void }; children: ReactNode }) => (
  <View style={{ flex: 1 }}>
    <View style={s.bar}>
      <IconButton icon="back" label="Back" onPress={p.onBack} />
      {p.right}
    </View>
    <ScrollView
      contentContainerStyle={s.list}
      refreshControl={p.refresh ? <RefreshControl refreshing={p.refresh.busy} onRefresh={p.refresh.run} tintColor={color.ink} /> : undefined}
    >
      <Text style={[type.headline, s.title]} accessibilityRole="header">
        {p.title}
      </Text>
      {p.children}
    </ScrollView>
  </View>
);

const Group = ({ label, items, icon, empty }: { label: string; items: Item[]; icon: (item: Item) => IconName; empty: string }) => (
  <View style={{ gap: 8 }}>
    <Text style={[type.small, s.group]} accessibilityRole="header">
      {label}
    </Text>
    {items.map((item, i) => (
      <Row key={`${i}-${item.title}`} icon={icon(item)} title={item.title} detail={item.detail} />
    ))}
    {!items.length && <Text style={[type.message, s.empty]}>{empty}</Text>}
  </View>
);

export function Tracking(p: { onBack: () => void; onSettings: () => void; onDisconnected: () => void }) {
  const [data, setData] = useState<Data | null>(null);
  const [problem, setProblem] = useState('');
  const [busy, setBusy] = useState(false);
  const { onDisconnected } = p;

  const load = useCallback(async () => {
    setBusy(true);
    setProblem('');
    try {
      setData(await getTracking());
    } catch (error) {
      if (error instanceof NotConnected) return onDisconnected();
      setProblem((error as Error).message);
    } finally {
      setBusy(false);
    }
  }, [onDisconnected]);
  useEffect(() => void load(), [load]);

  return (
    <Page title="What we're on" onBack={p.onBack} refresh={{ busy, run: load }} right={<IconButton icon="settings" label="Settings" onPress={p.onSettings} />}>
      {!!problem && <Text style={[type.message, s.empty]}>{problem}</Text>}
      {!!problem && <BigButton label="Try again" onPress={load} />}
      {data?.paused && <Row title="Paused" detail="No nudges until you tell me to start again." />}
      {data && (
        <>
          <Group label="Today" items={data.today} icon={(i) => (i as Data['today'][number]).kind} empty="Nothing planned. Tell me something and I'll hold on to it." />
          <Group label="Goals" items={data.goals} icon={() => 'goal'} empty="No goals yet. We can make a small one." />
          <Group label="Habits" items={data.habits} icon={() => 'habit'} empty="No habits yet." />
        </>
      )}
    </Page>
  );
}

const pauseLabel: Record<Pause, string> = { short: 'A short pause', normal: 'A normal pause', long: 'A long pause', press: 'I press you' };

export function Settings(p: { onBack: () => void; onLogin: () => void; onDisconnected: () => void }) {
  const [aloud, setAloud] = useState<boolean | null>(null);
  const [pause, setPauseState] = useState<Pause | null>(null);
  const [nudges, setNudges] = useState<boolean | null>(null);
  const [account, setAccount] = useState<Account | null>(null);
  const [sure, setSure] = useState<'leave' | 'delete' | null>(null);
  const [problem, setProblem] = useState('');
  const { onDisconnected } = p;
  useEffect(() => {
    void getReadAloud().then(setAloud);
    void getPause().then(setPauseState);
    void setUpNotifications().then(setNudges).catch(() => setNudges(false));
    getAccount()
      .then(setAccount)
      .catch((error) => (error instanceof NotConnected ? onDisconnected() : setProblem((error as Error).message)));
  }, [onDisconnected]);

  const remove = async () => {
    setProblem('');
    try {
      await deleteAccount();
      onDisconnected();
    } catch (error) {
      if (error instanceof NotConnected) return onDisconnected();
      setSure(null);
      setProblem((error as Error).message);
    }
  };

  return (
    <Page title="Settings" onBack={p.onBack}>
      {account && (
        <Row
          title={account.login ? 'Signed in' : 'Add a login'}
          detail={account.login ?? 'So you can get everything back on a new phone.'}
          onPress={account.login ? undefined : p.onLogin}
        />
      )}
      <Row
        title="Reads replies aloud"
        value={aloud === null ? '' : aloud ? 'When you talk' : 'Off'}
        onPress={() => {
          setAloud(!aloud);
          void setReadAloud(!aloud);
        }}
      />
      <Row
        title="I'm done talking after"
        value={pause ? pauseLabel[pause] : ''}
        onPress={() => {
          const all = Object.keys(pauses) as Pause[];
          const next = all[(all.indexOf(pause ?? 'normal') + 1) % all.length];
          setPauseState(next);
          void setPause(next);
        }}
      />
      <Row title="Nudges" value={nudges === null || !account ? '' : account.telegram ? (nudges ? 'Here and Telegram' : 'In Telegram') : nudges ? 'On' : 'Off'} onPress={nudges === false ? () => void Linking.openSettings() : undefined} />
      <Row
        title={sure === 'leave' ? 'Tap again to sign out' : 'Sign out on this phone'}
        detail={sure === 'leave' ? (account?.login ? 'Nothing is deleted. Sign in again to come back.' : "Nothing is deleted, but without a login you need a new code to come back.") : undefined}
        onPress={() => (sure === 'leave' ? void disconnect().catch(() => {}).finally(p.onDisconnected) : setSure('leave'))}
      />
      <Row
        title={sure === 'delete' ? 'Tap again to delete everything' : 'Delete my account'}
        detail={sure === 'delete' ? "Your chats, goals, habits, reminders and everything I know about you. This can't be undone." : undefined}
        onPress={() => (sure === 'delete' ? void remove() : setSure('delete'))}
      />
      <Row title="How I handle your data" onPress={() => void Linking.openURL(PRIVACY)} />
      {!!problem && <Text style={[type.label, s.note]}>{problem}</Text>}
      <Text style={[type.small, s.note]}>To change quiet hours, the morning brief or how many check-ins you get, just tell me in the chat.</Text>
    </Page>
  );
}

const s = StyleSheet.create({
  bar: { flexDirection: 'row', justifyContent: 'space-between', paddingHorizontal: 20, paddingTop: 10, paddingBottom: 4 },
  list: { paddingHorizontal: 20, paddingBottom: 28, gap: 8 },
  title: { paddingHorizontal: 8, paddingTop: 14, paddingBottom: 8 },
  group: { paddingHorizontal: 8, paddingTop: 10 },
  empty: { paddingHorizontal: 8, color: color.inkSoft },
  note: { paddingHorizontal: 8, paddingTop: 10 },
});

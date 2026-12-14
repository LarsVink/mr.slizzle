import * as Haptics from 'expo-haptics';
import { useCallback, useEffect, useRef, useState, type ComponentRef } from 'react';
import { Animated, AppState, BackHandler, Easing, Keyboard, Platform, Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';
import { getMessages, newClientId, NotConnected, sendMessage, type Message, type Place } from '../api';
import { Composer } from '../Composer';
import { Face, FACE_SIZE, useReducedMotion, type Mood } from '../Face';
import { listenForAnswers } from '../notifications';
import { dropPlace, syncPlaces } from '../places';
import type { Share } from '../shared';
import { color, type } from '../theme';
import { IconButton } from '../ui';
import { say, stopTalking, useListening } from '../voice';

const FACE_HEIGHT = FACE_SIZE + 16;
const SMALL = 0.62;
const TINY = 0.36; // while the keyboard is open
const REFRESH = 20_000;

type Pending = { id: string; text: string; spoken: boolean; picture?: string; failed: boolean; sentAt: number };

/** True when only the answer got lost on the way: the server does have the message. */
const arrived = (p: Pending, messages: Message[]) =>
  messages.some((m) => m.role === 'user' && m.text === p.text && Date.parse(m.at) > p.sentAt - 60_000);

/** Home and chat are one screen: press him and he moves to the top of the conversation. */
export function Talk({
  opened,
  chat,
  shared,
  listen,
  onListening,
  onShared,
  onOpened,
  onList,
  onPlace,
  onDisconnected,
}: {
  opened: number;
  /** Start in the chat instead of at home. */
  chat: boolean;
  /** Something from another app, to send to him right away. */
  shared: Share | null;
  /** Start listening right away: his face on the widget was tapped. */
  listen: boolean;
  onListening: () => void;
  onShared: () => void;
  onOpened: () => void;
  onList: () => void;
  onPlace: (place: Place) => void;
  onDisconnected: () => void;
}) {
  const [chatting, setChatting] = useState(chat || opened > 0);
  const [spot, setSpot] = useState<Place | null>(null); // a place he knows by name, but not yet where it is
  const [messages, setMessages] = useState<Message[]>([]);
  const [pending, setPending] = useState<Pending | null>(null);
  const [talking, setTalking] = useState(false);
  const [draft, setDraft] = useState('');
  const [problem, setProblem] = useState('');
  const [pressed, setPressed] = useState(false);
  const [height, setHeight] = useState(0);
  const [keyboard, setKeyboard] = useState(false);
  const thread = useRef<ComponentRef<typeof ScrollView>>(null);
  const talkTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const reduced = useReducedMotion();
  const waiting = useRef<Pending | null>(null);
  waiting.current = pending;
  const greeted = useRef(false);

  const refresh = useCallback(async () => {
    try {
      const latest = await getMessages();
      setMessages(latest);
      // Someone new has only his welcome, which asks the first question: open the chat on it.
      if (!greeted.current && latest.length === 1 && latest[0].role === 'assistant' && !latest[0].proactive) setChatting(true);
      greeted.current = true;
      const lost = waiting.current;
      if (lost?.failed && arrived(lost, latest)) {
        setPending(null);
        setProblem('');
      }
    } catch (error) {
      if (error instanceof NotConnected) onDisconnected();
    }
  }, [onDisconnected]);

  const checkPlaces = useCallback(() => {
    syncPlaces()
      .then(([next]) => setSpot(next ?? null))
      .catch(() => {});
  }, []);
  useEffect(checkPlaces, [checkPlaces]);

  // New messages can come from a nudge or from Telegram, so look again now and then while open.
  useEffect(() => {
    void refresh();
    const timer = setInterval(() => AppState.currentState === 'active' && void refresh(), REFRESH);
    const state = AppState.addEventListener('change', (next) => next === 'active' && void refresh());
    const stop = listenForAnswers(() => {
      setChatting(true);
      void refresh();
    });
    return () => {
      clearInterval(timer);
      state.remove();
      stop();
      clearTimeout(talkTimer.current);
      void stopTalking();
    };
  }, [refresh]);

  // A notification was tapped: show what he said.
  useEffect(() => {
    if (!opened) return;
    setChatting(true);
    void refresh();
    onOpened();
  }, [opened, onOpened, refresh]);

  const send = useCallback(
    async (text: string, spoken: boolean, retryId?: string, picture?: string) => {
      const id = retryId ?? newClientId();
      setProblem('');
      setChatting(true);
      const sentAt = Date.now();
      setPending({ id, text, spoken, picture, failed: false, sentAt });
      try {
        const { text: reply, replies } = await sendMessage(text, id, spoken, picture);
        const stamp = Date.now();
        const at = new Date().toISOString();
        setMessages((old) => [
          ...old,
          { id: stamp, role: 'user', text, proactive: false, at },
          { id: stamp + 1, role: 'assistant', text: reply, proactive: false, at, replies },
        ]);
        setPending(null);
        setTalking(true);
        if (spoken) void say(reply).finally(() => setTalking(false));
        else talkTimer.current = setTimeout(() => setTalking(false), Math.min(3500, 900 + reply.length * 12));
        void refresh();
        checkPlaces();
      } catch (error) {
        if (error instanceof NotConnected) return onDisconnected();
        setPending({ id, text, spoken, picture, failed: true, sentAt });
        setProblem((error as Error).message);
      }
    },
    [checkPlaces, onDisconnected, refresh],
  );

  useEffect(() => {
    if (!shared || (pending && !pending.failed)) return;
    onShared();
    if (shared.problem) {
      setChatting(true);
      setProblem(shared.problem);
      return;
    }
    if (pending?.failed && !pending.picture) setDraft((now) => now || pending.text); // don't lose what didn't get through
    void send(shared.text, false, undefined, shared.picture);
  }, [onShared, pending, send, shared]);

  const voice = useListening(
    useCallback((text: string) => void send(text, true), [send]),
    setProblem,
  );
  const thinking = !!pending && !pending.failed;
  const last = messages[messages.length - 1];
  const replies = !pending && !voice.listening && last?.role === 'assistant' ? (last.replies ?? []) : [];
  const mood: Mood = voice.listening ? 'listening' : thinking ? 'thinking' : talking ? 'talking' : 'resting';

  const pressFace = () => {
    if (Platform.OS !== 'web') void Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Medium).catch(() => {});
    if (voice.listening) return voice.finish();
    if (talking) {
      clearTimeout(talkTimer.current);
      void stopTalking();
      setTalking(false);
    }
    if (thinking) return;
    Keyboard.dismiss();
    setProblem('');
    setChatting(true);
    void voice.start();
  };

  useEffect(() => {
    if (!listen) return;
    onListening();
    if (!voice.listening) pressFace();
  });

  const submit = () => {
    const text = draft.trim();
    if (!text || thinking) return;
    setDraft('');
    void send(text, false);
  };

  const goHome = useCallback(() => {
    if (voice.listening) voice.cancel();
    Keyboard.dismiss();
    setProblem('');
    setChatting(false);
  }, [voice]);

  useEffect(() => {
    const sub = BackHandler.addEventListener('hardwareBackPress', () => {
      if (!chatting) return false;
      goHome();
      return true;
    });
    return () => sub.remove();
  }, [chatting, goHome]);

  useEffect(() => {
    const show = Keyboard.addListener('keyboardDidShow', () => setKeyboard(true));
    const hide = Keyboard.addListener('keyboardDidHide', () => setKeyboard(false));
    return () => {
      show.remove();
      hide.remove();
    };
  }, []);

  // Where he is: 0 is home, 1 the top of the chat, 2 the top with the keyboard open.
  const place = useRef(new Animated.Value(0)).current;
  const target = chatting ? (keyboard ? 2 : 1) : 0;
  useEffect(() => {
    Animated.timing(place, { toValue: target, duration: reduced ? 0 : 420, easing: Easing.out(Easing.cubic), useNativeDriver: true }).start();
  }, [place, reduced, target]);
  const topFor = (scale: number) => 10 - (FACE_HEIGHT * (1 - scale)) / 2;
  const homeScale = height ? Math.min(1, Math.max(0.4, (height - 270) / FACE_HEIGHT)) : 1;
  const translateY = place.interpolate({ inputRange: [0, 1, 2], outputRange: [Math.max(0, (height - FACE_HEIGHT) / 2 + 24), topFor(SMALL), topFor(TINY)] });
  const scale = place.interpolate({ inputRange: [0, 1, 2], outputRange: [homeScale, SMALL, TINY] });
  const faceSpace = FACE_HEIGHT * (keyboard ? TINY : SMALL) + 24;

  return (
    <View style={{ flex: 1 }} onLayout={(event) => setHeight(event.nativeEvent.layout.height)}>
      {!chatting && (
        <View style={s.greeting}>
          <Text style={[type.headline, { flex: 1 }]} accessibilityRole="header">
            Go on. I have nowhere to be.
          </Text>
          <IconButton icon="list" label="Today" onPress={onList} />
        </View>
      )}

      {chatting ? (
        <ScrollView
          ref={thread}
          style={{ marginTop: faceSpace }}
          contentContainerStyle={s.thread}
          keyboardShouldPersistTaps="handled"
          onContentSizeChange={() => thread.current?.scrollToEnd({ animated: !reduced })}
        >
          {messages.map((m) => (
            <Bubble key={m.id} mine={m.role === 'user'} text={m.text} />
          ))}
          {pending && <Bubble mine text={pending.text} />}
          {pending?.failed && (
            <Pressable onPress={() => void send(pending.text, pending.spoken, pending.id, pending.picture)} accessibilityRole="button" style={s.retry}>
              <Text style={[type.label, { color: color.paper }]}>Send again</Text>
            </Pressable>
          )}
          {voice.listening && !!voice.heard && <Bubble mine text={`${voice.heard} …`} />}
          {replies.length > 0 && (
            <View style={s.replies}>
              {replies.map((reply) => (
                <Pressable key={reply} onPress={() => void send(reply, false)} accessibilityRole="button" style={({ pressed: down }) => [s.reply, down && { opacity: 0.65 }]}>
                  <Text style={[type.label, { fontSize: 16 }]}>{reply}</Text>
                </Pressable>
              ))}
            </View>
          )}
          {spot && !thinking && !voice.listening && (
            <View style={s.replies}>
              <Pressable onPress={() => onPlace(spot)} accessibilityRole="button" style={({ pressed: down }) => [s.reply, s.spot, down && { opacity: 0.65 }]}>
                <Text style={[type.label, { fontSize: 16, color: color.paper }]}>I'm at {spot.name} now</Text>
              </Pressable>
              <Pressable
                onPress={() => {
                  setSpot(null);
                  void dropPlace(spot.id).catch(() => {});
                }}
                accessibilityRole="button"
                style={({ pressed: down }) => [s.reply, down && { opacity: 0.65 }]}
              >
                <Text style={[type.label, { fontSize: 16 }]}>Never mind</Text>
              </Pressable>
            </View>
          )}
          {!!problem && (
            <Text style={type.small} accessibilityLiveRegion="polite">
              {problem}
            </Text>
          )}
        </ScrollView>
      ) : (
        <View style={{ flex: 1 }} />
      )}

      <Animated.View style={[s.face, { transform: [{ translateY }, { scale }] }]} pointerEvents="box-none">
        <Pressable
          onPress={pressFace}
          onPressIn={() => setPressed(true)}
          onPressOut={() => setPressed(false)}
          accessibilityRole="button"
          accessibilityLabel={voice.listening ? 'Done talking' : thinking ? 'Mr. Slizzle is thinking' : 'Talk to Mr. Slizzle'}
        >
          <Face mood={mood} pressed={pressed} />
        </Pressable>
      </Animated.View>

      {chatting && (
        <View style={s.corner}>
          <IconButton icon="back" label="Back to home" onPress={goHome} />
        </View>
      )}

      <View style={s.footer}>
        <Composer
          draft={draft}
          setDraft={setDraft}
          placeholder={chatting ? 'Message' : 'Or type it'}
          label="Message"
          onSubmit={submit}
          voice={voice}
          onMic={chatting ? pressFace : undefined}
          onFocus={() => setChatting(true)}
        />
      </View>
    </View>
  );
}

const Bubble = ({ mine, text }: { mine: boolean; text: string }) => (
  <View style={mine ? s.mine : undefined}>
    <Text selectable style={type.chat}>
      {text}
    </Text>
  </View>
);

const s = StyleSheet.create({
  greeting: { flexDirection: 'row', alignItems: 'flex-start', gap: 8, paddingLeft: 28, paddingRight: 20, paddingTop: 22 },
  thread: { flexGrow: 1, justifyContent: 'flex-end', gap: 16, paddingHorizontal: 24, paddingTop: 12, paddingBottom: 18 },
  mine: { alignSelf: 'flex-end', maxWidth: '86%', backgroundColor: color.paper, borderRadius: 24, borderBottomRightRadius: 8, paddingHorizontal: 16, paddingVertical: 10 },
  retry: { alignSelf: 'flex-end', backgroundColor: color.ink, borderRadius: 24, paddingHorizontal: 20, minHeight: 48, justifyContent: 'center' },
  replies: { flexDirection: 'row', flexWrap: 'wrap', gap: 8 },
  reply: { backgroundColor: color.paper, borderRadius: 24, paddingHorizontal: 20, minHeight: 48, justifyContent: 'center' },
  spot: { backgroundColor: color.ink },
  face: { position: 'absolute', top: 0, left: 0, right: 0, alignItems: 'center' },
  corner: { position: 'absolute', top: 10, left: 20 },
  footer: { paddingHorizontal: 20, paddingBottom: 14 },
});

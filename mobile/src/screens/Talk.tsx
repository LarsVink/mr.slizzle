import * as Haptics from 'expo-haptics';
import { useCallback, useEffect, useRef, useState, type ComponentRef } from 'react';
import { Animated, AppState, BackHandler, Easing, Keyboard, Platform, Pressable, ScrollView, StyleSheet, Text, TextInput, View } from 'react-native';
import { getMessages, newClientId, NotConnected, sendMessage, type Message } from '../api';
import { Face, FACE_SIZE, useReducedMotion, type Mood } from '../Face';
import { listenForAnswers } from '../notifications';
import { color, font, type } from '../theme';
import { Icon, IconButton } from '../ui';
import { say, stopTalking, useListening } from '../voice';

const FACE_HEIGHT = FACE_SIZE + 16;
const SMALL = 0.62;
const TINY = 0.36; // while the keyboard is open
const REFRESH = 20_000;

type Pending = { id: string; text: string; spoken: boolean; failed: boolean; sentAt: number };

/** True when only the answer got lost on the way: the server does have the message. */
const arrived = (p: Pending, messages: Message[]) =>
  messages.some((m) => m.role === 'user' && m.text === p.text && Date.parse(m.at) > p.sentAt - 60_000);

/** Home and chat are one screen: press him and he moves to the top of the conversation. */
export function Talk({ opened, onOpened, onList, onDisconnected }: { opened: number; onOpened: () => void; onList: () => void; onDisconnected: () => void }) {
  const [chatting, setChatting] = useState(opened > 0);
  const [messages, setMessages] = useState<Message[]>([]);
  const [pending, setPending] = useState<Pending | null>(null);
  const [talking, setTalking] = useState(false);
  const [draft, setDraft] = useState('');
  const [problem, setProblem] = useState('');
  const [pressed, setPressed] = useState(false);
  const [height, setHeight] = useState(0);
  const [keyboard, setKeyboard] = useState(false);
  const thread = useRef<ComponentRef<typeof ScrollView>>(null);
  const input = useRef<ComponentRef<typeof TextInput>>(null);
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
    async (text: string, spoken: boolean, retryId?: string) => {
      const id = retryId ?? newClientId();
      setProblem('');
      setChatting(true);
      const sentAt = Date.now();
      setPending({ id, text, spoken, failed: false, sentAt });
      try {
        const { text: reply, replies } = await sendMessage(text, id, spoken);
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
      } catch (error) {
        if (error instanceof NotConnected) return onDisconnected();
        setPending({ id, text, spoken, failed: true, sentAt });
        setProblem((error as Error).message);
      }
    },
    [onDisconnected, refresh],
  );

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
          <IconButton icon="list" label="What we're on" onPress={onList} />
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
            <Pressable onPress={() => void send(pending.text, pending.spoken, pending.id)} accessibilityRole="button" style={s.retry}>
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
        {voice.listening ? (
          <View style={[s.composer, { backgroundColor: color.button }]}>
            <Wave volume={voice.volume} />
            <Text style={[type.label, { flex: 1 }]}>Listening</Text>
            <IconButton
              icon="keyboard"
              label="Type instead"
              background="transparent"
              size={52}
              onPress={() => {
                setDraft(voice.heard);
                voice.cancel();
                setTimeout(() => input.current?.focus(), 80);
              }}
            />
            <IconButton icon="check" label="Done talking" size={52} onPress={voice.finish} />
          </View>
        ) : (
          <View style={s.composer}>
            <TextInput
              ref={input}
              value={draft}
              onChangeText={setDraft}
              onFocus={() => setChatting(true)}
              placeholder={chatting ? 'Message' : 'Or type it'}
              placeholderTextColor={color.inkSoft}
              accessibilityLabel="Message"
              multiline
              maxLength={4000}
              rows={Platform.OS === 'web' ? 1 : undefined}
              style={s.input}
            />
            {draft.trim() ? (
              <IconButton icon="send" label="Send" background={color.button} size={52} onPress={submit} />
            ) : chatting ? (
              <IconButton icon="mic" label="Talk" background={color.button} size={52} onPress={pressFace} />
            ) : (
              <View style={s.hint}>
                <Icon name="keyboard" />
              </View>
            )}
          </View>
        )}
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

const bars = [0.35, 0.6, 1, 0.7, 0.45, 0.9, 0.55, 0.8, 0.4];
const Wave = ({ volume }: { volume: number }) => (
  <View style={s.wave} accessibilityElementsHidden importantForAccessibility="no-hide-descendants">
    {bars.map((b, i) => (
      <View key={i} style={{ width: 3, height: 5 + 22 * b * volume, borderRadius: 2, backgroundColor: color.onButton }} />
    ))}
  </View>
);

const s = StyleSheet.create({
  greeting: { flexDirection: 'row', alignItems: 'flex-start', gap: 8, paddingLeft: 28, paddingRight: 20, paddingTop: 22 },
  thread: { flexGrow: 1, justifyContent: 'flex-end', gap: 16, paddingHorizontal: 24, paddingTop: 12, paddingBottom: 18 },
  mine: { alignSelf: 'flex-end', maxWidth: '86%', backgroundColor: color.paper, borderRadius: 24, borderBottomRightRadius: 8, paddingHorizontal: 16, paddingVertical: 10 },
  retry: { alignSelf: 'flex-end', backgroundColor: color.ink, borderRadius: 24, paddingHorizontal: 20, minHeight: 48, justifyContent: 'center' },
  replies: { flexDirection: 'row', flexWrap: 'wrap', gap: 8 },
  reply: { backgroundColor: color.paper, borderRadius: 24, paddingHorizontal: 20, minHeight: 48, justifyContent: 'center' },
  face: { position: 'absolute', top: 0, left: 0, right: 0, alignItems: 'center' },
  corner: { position: 'absolute', top: 10, left: 20 },
  footer: { paddingHorizontal: 20, paddingBottom: 14 },
  composer: { flexDirection: 'row', alignItems: 'flex-end', backgroundColor: color.paper, borderRadius: 32, padding: 6, paddingLeft: 22, minHeight: 64, gap: 6 },
  input: { flex: 1, minHeight: 52, maxHeight: 140, paddingVertical: 12, paddingHorizontal: 0, fontFamily: font.medium, fontSize: 17, color: color.ink, textAlignVertical: 'center', ...(Platform.OS === 'web' ? ({ outlineStyle: 'none' } as object) : {}) },
  hint: { width: 52, height: 52, alignItems: 'center', justifyContent: 'center' },
  wave: { flexDirection: 'row', alignItems: 'center', gap: 3, height: 52, marginRight: 8 },
});

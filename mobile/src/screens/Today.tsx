import * as Haptics from 'expo-haptics';
import { useCallback, useEffect, useRef, useState } from 'react';
import { AppState, KeyboardAvoidingView, Modal, Platform, Pressable, StyleSheet, Text, TextInput, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { addTask, changeTask, getToday, NotConnected, type Task, type TaskAction, type Today as Data } from '../api';
import { Composer } from '../Composer';
import { Face, FACE_SIZE } from '../Face';
import { color, font, type } from '../theme';
import { BigButton, Icon, IconButton, Page, Row } from '../ui';
import { useListening } from '../voice';

const REFRESH = 30_000;
const UNDO_FOR = 8_000;
const SETTLE = 450; // show the check mark for a moment before the task moves down
const FACE = 0.72;

const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

/** One short list for today. The first open task is the one to start with. */
export function Today(p: { onBack: () => void; onGoals: () => void; onDisconnected: () => void }) {
  const [tasks, setTasks] = useState<Task[] | null>(null);
  const [events, setEvents] = useState<Data['events']>([]);
  const [paused, setPaused] = useState(false);
  const [draft, setDraft] = useState('');
  const [problem, setProblem] = useState('');
  const [refreshing, setRefreshing] = useState(false);
  const [open, setOpen] = useState<Task | null>(null);
  const [thinking, setThinking] = useState<number | null>(null);
  const [undo, setUndo] = useState<{ task: Task; text: string } | null>(null);
  const { onDisconnected } = p;

  // Changes go to the server one by one, and only the last answer is shown, so quick taps can't undo each other.
  const line = useRef<Promise<unknown>>(Promise.resolve());
  const busy = useRef(0);
  const changes = useRef(0);

  const failed = useCallback(
    (error: unknown) => {
      if (error instanceof NotConnected) onDisconnected();
      else setProblem((error as Error).message);
    },
    [onDisconnected],
  );

  const load = useCallback(
    async (quiet = false) => {
      const before = changes.current;
      try {
        const data = await getToday();
        if (busy.current || before !== changes.current) return; // something changed meanwhile, so this is out of date
        setTasks(data.tasks);
        setEvents(data.events);
        setPaused(data.paused);
        if (!quiet) setProblem('');
      } catch (error) {
        if (!quiet || error instanceof NotConnected) failed(error);
      }
    },
    [failed],
  );

  useEffect(() => {
    void load();
    const timer = setInterval(() => AppState.currentState === 'active' && void load(true), REFRESH);
    const state = AppState.addEventListener('change', (next) => next === 'active' && void load(true));
    return () => {
      clearInterval(timer);
      state.remove();
    };
  }, [load]);

  const change = useCallback(
    async (job: () => Promise<{ tasks: Task[] }>, settle = 0): Promise<boolean> => {
      setProblem('');
      busy.current++;
      changes.current++;
      const mine = line.current.then(job);
      line.current = mine.catch(() => {});
      let result: Task[] | null = null;
      try {
        [{ tasks: result }] = await Promise.all([mine, wait(settle)]);
      } catch (error) {
        failed(error);
      }
      busy.current--;
      if (busy.current === 0) {
        if (result) setTasks(result);
        else void load(true);
      }
      return result !== null;
    },
    [failed, load],
  );

  const act = async (task: Task, action: TaskAction, title?: string) => {
    setOpen(null);
    const mark = (done: boolean) => setTasks((all) => all && all.map((t) => (t.id === task.id ? { ...t, done } : t)));
    if (action === 'done' || action === 'undo') {
      if (Platform.OS !== 'web') void Haptics.selectionAsync().catch(() => {});
      mark(action === 'done');
    }
    if (action === 'done') setUndo({ task, text: `Done: ${task.title}` });
    else if (action === 'remove') setUndo({ task, text: `Removed: ${task.title}` });
    else setUndo(null);
    if (action === 'smaller') setThinking(task.id);
    const ok = await change(() => changeTask(task.id, action, title), action === 'done' ? SETTLE : 0);
    if (action === 'smaller') setThinking(null);
    if (ok) return;
    setUndo(null);
    if (action === 'done') mark(false);
  };

  useEffect(() => {
    if (!undo) return;
    const timer = setTimeout(() => setUndo(null), UNDO_FOR);
    return () => clearTimeout(timer);
  }, [undo]);

  const add = useCallback(
    async (text: string) => {
      const title = text.trim();
      if (!title) return;
      setDraft('');
      setUndo(null);
      if (!(await change(() => addTask(title)))) setDraft((now) => now || title);
    },
    [change],
  );
  const voice = useListening(
    useCallback((text: string) => void add(text), [add]),
    setProblem,
  );

  const first = tasks?.find((t) => !t.done);
  const finished = !!tasks?.length && !first;

  return (
    <>
      <Page
        title={finished ? 'That was the lot.' : 'Today'}
        onBack={p.onBack}
        right={<IconButton icon="goal" label="Goals and habits" onPress={p.onGoals} />}
        refresh={{
          busy: refreshing,
          run: () => {
            setRefreshing(true);
            void load().finally(() => setRefreshing(false));
          },
        }}
        footer={
          <View style={{ gap: 8 }}>
            {undo && (
              <View style={s.undo} accessibilityLiveRegion="polite">
                <Text style={[type.small, { color: color.paper, flex: 1 }]} numberOfLines={1}>
                  {undo.text}
                </Text>
                <Pressable onPress={() => void act(undo.task, 'undo')} accessibilityRole="button" style={({ pressed }) => [s.undoButton, pressed && { opacity: 0.65 }]}>
                  <Text style={[type.label, { color: color.button }]}>Undo</Text>
                </Pressable>
              </View>
            )}
            <Composer
              single
              draft={draft}
              setDraft={setDraft}
              placeholder="Add something for today"
              label="Add something for today"
              onSubmit={() => void add(draft)}
              voice={voice}
              onMic={() => void voice.start()}
            />
          </View>
        }
      >
        {!!problem && (
          <Text style={[type.chat, s.text]} accessibilityLiveRegion="polite">
            {problem}
          </Text>
        )}
        {!!problem && !tasks && <BigButton label="Try again" onPress={() => void load()} />}
        {paused && <Row title="Paused" detail="No nudges until you tell me to start again." />}
        {tasks?.length === 0 && <Text style={[type.chat, s.text]}>Nothing on it. Add something, or tell me in the chat.</Text>}
        {finished && (
          <>
            <Text style={[type.chat, s.text]}>Go and do nothing. I'll supervise.</Text>
            <View style={s.face} accessibilityElementsHidden importantForAccessibility="no-hide-descendants">
              <View style={{ transform: [{ scale: FACE }] }}>
                <Face mood="resting" />
              </View>
            </View>
          </>
        )}
        {tasks?.map((task) => (
          <TaskRow
            key={task.id}
            task={task}
            first={task === first}
            thinking={thinking === task.id}
            onCheck={() => void act(task, task.done ? 'undo' : 'done')}
            onOpen={() => setOpen(task)}
          />
        ))}
        {voice.listening && !!voice.heard && <Text style={[type.chat, s.text]}>{voice.heard} …</Text>}
        {events.length > 0 && (
          <>
            <Text style={[type.small, s.group]} accessibilityRole="header">
              Appointments
            </Text>
            {events.map((event, i) => (
              <Row key={`${i}-${event.title}`} icon="event" title={event.title} detail={event.detail} />
            ))}
          </>
        )}
      </Page>
      {open && <Options task={open} first={open.id === first?.id} onClose={() => setOpen(null)} onPick={(action, title) => void act(open, action, title)} />}
    </>
  );
}

const TaskRow = (p: { task: Task; first: boolean; thinking: boolean; onCheck: () => void; onOpen: () => void }) => {
  const { task, first } = p;
  const detail = p.thinking ? 'Making it smaller' : task.detail;
  return (
    <View style={[s.row, first && s.firstRow, task.done && s.doneRow]}>
      <Pressable
        onPress={p.onCheck}
        hitSlop={4}
        accessibilityRole="checkbox"
        accessibilityState={{ checked: task.done }}
        aria-checked={task.done}
        accessibilityLabel={task.title}
        style={({ pressed }) => [first ? s.firstTap : s.tap, pressed && { opacity: 0.5 }]}
      >
        <View style={[s.ring, first && s.firstRing, task.done && s.doneRing]}>
          {task.done && (
            <View style={{ transform: [{ scale: 0.75 }] }}>
              <Icon name="check" />
            </View>
          )}
        </View>
      </Pressable>
      <Pressable
        onPress={p.onOpen}
        disabled={task.done}
        accessibilityRole="button"
        accessibilityHint="More options"
        style={({ pressed }) => [s.words, pressed && { opacity: 0.65 }]}
      >
        <Text style={[first ? s.firstTitle : type.label, task.done && s.doneTitle]}>{task.title}</Text>
        {!!detail && <Text style={type.small}>{detail}</Text>}
      </Pressable>
    </View>
  );
};

/** What else can be done with a task. Opens when its words are tapped. */
function Options(p: { task: Task; first: boolean; onClose: () => void; onPick: (action: TaskAction, title?: string) => void }) {
  const [title, setTitle] = useState<string | null>(null); // while changing the words
  const { bottom } = useSafeAreaInsets();
  const rename = () => (title?.trim() && title.trim() !== p.task.title ? p.onPick('rename', title.trim()) : p.onClose());
  return (
    <Modal transparent animationType="fade" onRequestClose={p.onClose} statusBarTranslucent navigationBarTranslucent>
      <KeyboardAvoidingView behavior="padding" style={s.over}>
        <Pressable style={s.dim} onPress={p.onClose} accessibilityRole="button" accessibilityLabel="Close" />
        <View style={[s.sheet, { paddingBottom: 20 + bottom }]}>
          {title === null ? (
            <>
              <Text style={[s.sheetTitle, s.text]} accessibilityRole="header">
                {p.task.title}
              </Text>
              {!p.first && <Row title="Start with this one" onPress={() => p.onPick('first')} />}
              <Row title="Make it smaller" onPress={() => p.onPick('smaller')} />
              <Row title="Not today" value="Back tomorrow" onPress={() => p.onPick('tomorrow')} />
              <Row title="Change the words" onPress={() => setTitle(p.task.title)} />
              <Row title="Remove it" onPress={() => p.onPick('remove')} />
            </>
          ) : (
            <>
              <TextInput
                autoFocus
                value={title}
                onChangeText={setTitle}
                maxLength={200}
                accessibilityLabel="Task"
                returnKeyType="done"
                onSubmitEditing={rename}
                style={s.field}
              />
              <BigButton label="Save" onPress={rename} disabled={!title.trim()} />
            </>
          )}
        </View>
      </KeyboardAvoidingView>
    </Modal>
  );
}

const faceBox = FACE_SIZE * FACE + 32;

const s = StyleSheet.create({
  text: { paddingHorizontal: 8, paddingBottom: 6 },
  group: { paddingHorizontal: 8, paddingTop: 10 },
  face: { flexGrow: 1, flexBasis: faceBox, flexShrink: 0, alignItems: 'center', justifyContent: 'center', overflow: 'hidden' },
  row: { flexDirection: 'row', alignItems: 'center', backgroundColor: color.paper, borderRadius: 24, gap: 6, paddingLeft: 8, paddingRight: 18, minHeight: 64 },
  firstRow: { borderRadius: 30, gap: 8, paddingLeft: 12, minHeight: 92 },
  doneRow: { backgroundColor: 'rgba(255,255,255,0.5)' },
  tap: { width: 48, height: 48, alignItems: 'center', justifyContent: 'center' },
  firstTap: { width: 56, height: 56, alignItems: 'center', justifyContent: 'center' },
  ring: { width: 28, height: 28, borderRadius: 14, borderWidth: 2.2, borderColor: color.ink, alignItems: 'center', justifyContent: 'center' },
  firstRing: { width: 40, height: 40, borderRadius: 20, borderWidth: 2.6 },
  doneRing: { borderWidth: 0, backgroundColor: color.button },
  words: { flex: 1, alignSelf: 'stretch', justifyContent: 'center', paddingVertical: 10, gap: 2 },
  firstTitle: { ...type.message, fontFamily: font.bold, lineHeight: 25 },
  doneTitle: { color: color.inkSoft, textDecorationLine: 'line-through' },
  undo: { flexDirection: 'row', alignItems: 'center', backgroundColor: color.ink, borderRadius: 24, paddingLeft: 20, paddingRight: 8, gap: 8 },
  undoButton: { minHeight: 48, justifyContent: 'center', paddingHorizontal: 12 },
  over: { flex: 1, justifyContent: 'flex-end' },
  dim: { position: 'absolute', top: 0, bottom: 0, left: 0, right: 0, backgroundColor: 'rgba(27,39,51,0.45)' },
  sheet: { backgroundColor: color.page, borderTopLeftRadius: 32, borderTopRightRadius: 32, paddingHorizontal: 20, paddingTop: 26, gap: 8 },
  sheetTitle: { fontFamily: font.semibold, fontSize: 30, lineHeight: 34, letterSpacing: -0.4, color: color.ink },
  field: { backgroundColor: color.paper, borderRadius: 24, minHeight: 64, paddingHorizontal: 20, fontFamily: font.medium, fontSize: 17, color: color.ink, ...(Platform.OS === 'web' ? ({ outlineStyle: 'none' } as object) : {}) },
});

import * as Speech from 'expo-speech';
import { ExpoSpeechRecognitionModule, useSpeechRecognitionEvent } from 'expo-speech-recognition';
import { useCallback, useEffect, useRef, useState } from 'react';
import { read, write } from './storage';

/** The phone does the listening and the talking, so no sound is sent to Mr. Slizzle's server. */

const LANGUAGE = 'en-US';

/**
 * How long a silence has to be before he takes it as "done". The app measures this itself, because
 * phones differ a lot in how quickly their own speech recognition gives up.
 */
export const pauses = { short: 1500, normal: 2500, long: 5000, press: null } as const;
export type Pause = keyof typeof pauses;
const PAUSE = 'pause';
export const getPause = async (): Promise<Pause> => {
  const saved = await read(PAUSE);
  return saved && saved in pauses ? (saved as Pause) : 'normal';
};
export const setPause = (pause: Pause) => write(PAUSE, pause);

const FIRST_WORDS = 10_000; // time to start talking
const WRAP_UP = 2500; // if the phone never reports that it stopped, carry on anyway

export function useListening(onDone: (text: string) => void, onProblem: (text: string) => void) {
  const [listening, setListening] = useState(false);
  const [heard, setHeard] = useState('');
  const [volume, setVolume] = useState(0);
  const finished = useRef(''); // sentences that won't change any more
  const latest = useRef('');
  const outcome = useRef<'send' | 'drop' | null>(null);
  const active = useRef(false);
  const silence = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const wait = useRef<number | null>(pauses.normal);

  const close = () => {
    clearTimeout(silence.current);
    if (!active.current) return;
    active.current = false;
    setListening(false);
    setVolume(0);
    setHeard('');
    const text = latest.current;
    latest.current = finished.current = '';
    if (outcome.current !== 'drop' && text) onDone(text);
    outcome.current = null;
  };
  const closeNow = useRef(close);
  closeNow.current = close;

  const finish = useCallback(() => {
    if (!active.current || outcome.current) return;
    outcome.current = 'send';
    clearTimeout(silence.current);
    silence.current = setTimeout(() => closeNow.current(), WRAP_UP);
    ExpoSpeechRecognitionModule.stop();
  }, []);

  useEffect(
    () => () => {
      clearTimeout(silence.current);
      if (active.current) ExpoSpeechRecognitionModule.abort();
      active.current = false;
    },
    [],
  );

  useSpeechRecognitionEvent('result', (event) => {
    const text = event.results[0]?.transcript ?? '';
    const all = `${finished.current} ${text}`.trim();
    if (!active.current) return;
    if (event.isFinal) finished.current = all;
    if (all === latest.current) return; // the same words again are not new speech
    latest.current = all;
    setHeard(all);
    if (outcome.current) return; // already wrapping up
    clearTimeout(silence.current);
    if (wait.current !== null) silence.current = setTimeout(finish, wait.current);
  });
  useSpeechRecognitionEvent('volumechange', (event) => setVolume(Math.max(0, Math.min(1, (event.value + 2) / 12))));
  useSpeechRecognitionEvent('error', (event) => {
    if (event.error === 'aborted') return;
    if (event.error === 'not-allowed') onProblem("I can't hear you without the microphone. You can allow it in your phone's settings, or type.");
    else if (event.error !== 'no-speech' || !latest.current) onProblem(event.error === 'no-speech' ? "I didn't hear anything. Press me to try again." : 'Listening stopped working for a moment. Try again, or type.');
  });
  useSpeechRecognitionEvent('end', close);

  const start = useCallback(async () => {
    Speech.stop();
    const permission = await ExpoSpeechRecognitionModule.requestPermissionsAsync();
    if (!permission.granted) return onProblem("I can't hear you without the microphone. You can allow it in your phone's settings, or type.");
    if (!ExpoSpeechRecognitionModule.isRecognitionAvailable()) return onProblem("This phone has no speech recognition turned on, so you'll have to type.");
    wait.current = pauses[await getPause()];
    latest.current = finished.current = '';
    outcome.current = null;
    active.current = true;
    setHeard('');
    setListening(true);
    clearTimeout(silence.current);
    silence.current = setTimeout(() => {
      onProblem("I didn't hear anything. Press me to try again.");
      finish();
    }, FIRST_WORDS);
    // Keeps listening through short gaps; the timer above decides when you're done.
    ExpoSpeechRecognitionModule.start({
      lang: LANGUAGE,
      interimResults: true,
      continuous: true,
      addsPunctuation: true,
      volumeChangeEventOptions: { enabled: true, intervalMillis: 120 },
    });
  }, [finish, onProblem]);

  const cancel = useCallback(() => {
    outcome.current = 'drop';
    ExpoSpeechRecognitionModule.abort();
    closeNow.current();
  }, []);

  return { listening, heard, volume, start, finish, cancel };
}

export type Listening = ReturnType<typeof useListening>;

const READ_ALOUD = 'read-aloud';
export const getReadAloud = async () => (await read(READ_ALOUD)) !== 'off';
export const setReadAloud = (on: boolean) => write(READ_ALOUD, on ? 'on' : 'off');

/** Reads a reply aloud. Resolves when he has finished talking. */
export async function say(text: string): Promise<void> {
  if (!(await getReadAloud())) return;
  const clean = text.replace(/https?:\/\/\S+/g, 'the link I sent').replace(/[*_`#>]/g, '');
  await new Promise<void>((resolve) => {
    Speech.speak(clean, { language: LANGUAGE, pitch: 0.85, rate: 0.98, onDone: () => resolve(), onStopped: () => resolve(), onError: () => resolve() });
  });
}

export const stopTalking = () => Speech.stop();

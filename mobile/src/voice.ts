import * as Speech from 'expo-speech';
import { ExpoSpeechRecognitionModule, useSpeechRecognitionEvent } from 'expo-speech-recognition';
import { useCallback, useRef, useState } from 'react';
import { read, write } from './storage';

/** The phone does the listening and the talking, so no sound is sent to Mr. Slizzle's server. */

const LANGUAGE = 'en-US';

export function useListening(onDone: (text: string) => void, onProblem: (text: string) => void) {
  const [listening, setListening] = useState(false);
  const [heard, setHeard] = useState('');
  const [volume, setVolume] = useState(0);
  const finished = useRef(''); // sentences that won't change any more
  const latest = useRef('');
  const outcome = useRef<'send' | 'drop' | null>(null);

  useSpeechRecognitionEvent('result', (event) => {
    const text = event.results[0]?.transcript ?? '';
    const all = `${finished.current} ${text}`.trim();
    if (event.isFinal) finished.current = all;
    latest.current = all;
    setHeard(all);
  });
  useSpeechRecognitionEvent('volumechange', (event) => setVolume(Math.max(0, Math.min(1, (event.value + 2) / 12))));
  useSpeechRecognitionEvent('error', (event) => {
    if (event.error === 'aborted') return;
    if (event.error === 'not-allowed') onProblem("I can't hear you without the microphone. You can allow it in your phone's settings, or type.");
    else if (event.error !== 'no-speech' || !latest.current) onProblem(event.error === 'no-speech' ? "I didn't hear anything. Press me to try again." : 'Listening stopped working for a moment. Try again, or type.');
  });
  useSpeechRecognitionEvent('end', () => {
    setListening(false);
    setVolume(0);
    const text = latest.current;
    if (outcome.current !== 'drop' && text) onDone(text);
    outcome.current = null;
    latest.current = finished.current = '';
    setHeard('');
  });

  const start = useCallback(async () => {
    Speech.stop();
    const permission = await ExpoSpeechRecognitionModule.requestPermissionsAsync();
    if (!permission.granted) return onProblem("I can't hear you without the microphone. You can allow it in your phone's settings, or type.");
    if (!ExpoSpeechRecognitionModule.isRecognitionAvailable()) return onProblem("This phone has no speech recognition turned on, so you'll have to type.");
    latest.current = finished.current = '';
    outcome.current = null;
    setHeard('');
    setListening(true);
    // Keeps listening through pauses: thinking out loud has gaps, and being cut off is annoying.
    ExpoSpeechRecognitionModule.start({
      lang: LANGUAGE,
      interimResults: true,
      continuous: true,
      addsPunctuation: true,
      volumeChangeEventOptions: { enabled: true, intervalMillis: 120 },
    });
  }, [onProblem]);

  const finish = useCallback(() => {
    outcome.current = 'send';
    ExpoSpeechRecognitionModule.stop();
  }, []);
  const cancel = useCallback(() => {
    outcome.current = 'drop';
    ExpoSpeechRecognitionModule.abort();
  }, []);

  return { listening, heard, volume, start, finish, cancel };
}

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

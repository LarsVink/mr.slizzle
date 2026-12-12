import { useEffect, useRef, useState } from 'react';
import { AccessibilityInfo, Animated, Easing, StyleSheet, View } from 'react-native';
import { color } from './theme';

export type Mood = 'resting' | 'listening' | 'thinking' | 'talking';

/** Measurements from the Figma component, drawn at 264 points across. */
export const FACE_SIZE = 264;
const EDGE = 16;
const EYE = { width: 66, height: 78 };
const looks: Record<Mood, { lid: number; x: number; y: number; mouth: [number, number] }> = {
  resting: { lid: 0.46, x: 0, y: 8, mouth: [44, 7] },
  listening: { lid: 0, x: 0, y: 0, mouth: [22, 7] },
  thinking: { lid: 0.26, x: 12, y: -10, mouth: [30, 7] },
  talking: { lid: 0.34, x: 0, y: 4, mouth: [46, 30] },
};

function useGlide(to: number, duration = 260) {
  const value = useRef(new Animated.Value(to)).current;
  useEffect(() => {
    Animated.timing(value, { toValue: to, duration, easing: Easing.out(Easing.cubic), useNativeDriver: false }).start();
  }, [to, duration, value]);
  return value;
}

export function useReducedMotion() {
  const [reduced, setReduced] = useState(false);
  useEffect(() => {
    AccessibilityInfo.isReduceMotionEnabled().then(setReduced).catch(() => {});
    const sub = AccessibilityInfo.addEventListener('reduceMotionChanged', setReduced);
    return () => sub.remove();
  }, []);
  return reduced;
}

export function Face({ mood, pressed = false }: { mood: Mood; pressed?: boolean }) {
  const reduced = useReducedMotion();
  const [blink, setBlink] = useState(false);
  const [open, setOpen] = useState(true);
  const look = looks[mood];

  useEffect(() => {
    if (reduced) return;
    let close: ReturnType<typeof setTimeout>;
    const timer = setInterval(() => {
      setBlink(true);
      close = setTimeout(() => setBlink(false), 140);
    }, 4300);
    return () => {
      clearInterval(timer);
      clearTimeout(close);
      setBlink(false);
    };
  }, [reduced]);

  useEffect(() => {
    setOpen(true);
    if (mood !== 'talking' || reduced) return;
    const timer = setInterval(() => setOpen((o) => !o), 190);
    return () => clearInterval(timer);
  }, [mood, reduced]);

  const lid = useGlide(EYE.height * (blink ? 1 : look.lid), blink ? 70 : 220);
  const px = useGlide(17 + look.x);
  const py = useGlide(23 + look.y);
  const mouthW = useGlide(look.mouth[0] - (open ? 0 : 10), 120);
  const mouthH = useGlide(mood === 'talking' && !open ? 12 : look.mouth[1], 120);
  const down = useGlide(pressed || mood === 'listening' ? 8 : 0, 90);

  const ring = useRef(new Animated.Value(0)).current;
  useEffect(() => {
    if (mood !== 'listening') {
      ring.setValue(0);
      return;
    }
    if (reduced) {
      ring.setValue(1);
      return;
    }
    const loop = Animated.loop(
      Animated.sequence([
        Animated.timing(ring, { toValue: 1, duration: 900, easing: Easing.inOut(Easing.quad), useNativeDriver: true }),
        Animated.timing(ring, { toValue: 0.35, duration: 900, easing: Easing.inOut(Easing.quad), useNativeDriver: true }),
      ]),
    );
    loop.start();
    return () => loop.stop();
  }, [mood, reduced, ring]);

  return (
    <View style={s.box}>
      {[
        [340, 0.14],
        [304, 0.24],
      ].map(([size, opacity]) => (
        <Animated.View
          key={size}
          style={[s.ring, { width: size, height: size, borderRadius: size / 2, left: (FACE_SIZE - size) / 2, top: (FACE_SIZE + EDGE - size) / 2, opacity: Animated.multiply(ring, opacity) }]}
        />
      ))}
      <View style={[s.circle, { top: EDGE, backgroundColor: color.buttonEdge }]} />
      <Animated.View style={[s.circle, { top: down, backgroundColor: color.button }]}>
        {[58, 140].map((left) => (
          <View key={left} style={[s.eye, { left }]}>
            <Animated.View style={[s.pupil, { left: px, top: py }]} />
            <Animated.View style={[s.lid, { height: lid }]} />
          </View>
        ))}
        <View style={s.mouthRow}>
          <Animated.View style={{ width: mouthW, height: mouthH, borderRadius: 15, backgroundColor: color.mouth, marginLeft: mood === 'thinking' ? 28 : 0 }} />
        </View>
      </Animated.View>
    </View>
  );
}

const s = StyleSheet.create({
  box: { width: FACE_SIZE, height: FACE_SIZE + EDGE },
  ring: { position: 'absolute', backgroundColor: color.button },
  circle: { position: 'absolute', left: 0, width: FACE_SIZE, height: FACE_SIZE, borderRadius: FACE_SIZE / 2 },
  eye: { position: 'absolute', top: 72, width: EYE.width, height: EYE.height, borderRadius: EYE.width / 2, backgroundColor: color.eye, overflow: 'hidden' },
  pupil: { position: 'absolute', width: 32, height: 32, borderRadius: 16, backgroundColor: color.pupil },
  lid: { position: 'absolute', left: 0, right: 0, top: 0, backgroundColor: color.lid },
  mouthRow: { position: 'absolute', top: 170, left: 0, right: 0, alignItems: 'center' },
});

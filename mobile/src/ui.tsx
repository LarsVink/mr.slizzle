import type { ReactNode } from 'react';
import { Pressable, RefreshControl, ScrollView, StyleSheet, Text, View, type StyleProp, type ViewStyle } from 'react-native';
import Svg, { Circle, Path, Rect } from 'react-native-svg';
import { color, type } from './theme';

const shapes = {
  mic: (
    <>
      <Rect x="9" y="2.5" width="6" height="12" rx="3" />
      <Path d="M5 11a7 7 0 0 0 14 0M12 18v3.5" />
    </>
  ),
  keyboard: (
    <>
      <Rect x="2" y="5" width="20" height="14" rx="3" />
      <Path d="M6.500 9.500h.01M10.200 9.500h.01M13.800 9.500h.01M17.500 9.500h.01M8 14.500h8" />
    </>
  ),
  send: <Path d="M12 19V5M5.500 11.500 12 5l6.500 6.500" />,
  check: <Path d="M5 12.500 10 17.500 19.500 7" />,
  list: <Path d="M4 7h16M4 12h16M4 17h10" />,
  settings: (
    <>
      <Path d="M4 7h9M19 7h1M4 17h1M11 17h9" />
      <Circle cx="16" cy="7" r="2.6" />
      <Circle cx="8" cy="17" r="2.6" />
    </>
  ),
  back: <Path d="M14.500 5.500 8 12l6.500 6.500" />,
  task: <Circle cx="12" cy="12" r="8.5" />,
  event: (
    <>
      <Rect x="3.5" y="5" width="17" height="15.5" rx="3" />
      <Path d="M3.500 10h17M8 2.800v4M16 2.800v4" />
    </>
  ),
  reminder: <Path d="M6 9a6 6 0 0 1 12 0c0 6 2.500 7.500 2.500 7.500h-17S6 15 6 9M10 20.500h4" />,
  habit: <Path d="M4 11a7.500 7.500 0 0 1 13.200-4.200L20 9.500M20 4.500v5h-5M20 13a7.500 7.500 0 0 1-13.200 4.200L4 14.500M4 19.500v-5h5" />,
  goal: <Path d="M6 21V4M6 5h11l-2.500 4L17 13H6" />,
} as const;

export type IconName = keyof typeof shapes;

export const Icon = ({ name, tint = color.ink }: { name: IconName; tint?: string }) => (
  <Svg width={24} height={24} viewBox="0 0 24 24" fill="none" stroke={tint} strokeWidth={2.2} strokeLinecap="round" strokeLinejoin="round">
    {shapes[name]}
  </Svg>
);

export const IconButton = (p: { icon: IconName; label: string; onPress: () => void; background?: string; tint?: string; size?: number }) => (
  <Pressable
    onPress={p.onPress}
    accessibilityRole="button"
    accessibilityLabel={p.label}
    hitSlop={6}
    style={({ pressed }) => [s.round, { width: p.size ?? 48, height: p.size ?? 48, backgroundColor: p.background ?? color.paper, opacity: pressed ? 0.65 : 1 }]}
  >
    <Icon name={p.icon} tint={p.tint} />
  </Pressable>
);

export const BigButton = (p: { label: string; onPress: () => void; disabled?: boolean; quiet?: boolean }) => (
  <Pressable
    onPress={p.onPress}
    disabled={p.disabled}
    accessibilityRole="button"
    style={({ pressed }) => [s.big, p.quiet && { backgroundColor: color.paper }, { opacity: p.disabled ? 0.4 : pressed ? 0.8 : 1 }]}
  >
    <Text style={[type.label, { color: p.quiet ? color.ink : color.paper }]}>{p.label}</Text>
  </Pressable>
);

export const Row = (p: { icon?: IconName; title: string; detail?: string; value?: ReactNode; checked?: boolean; onPress?: () => void; style?: StyleProp<ViewStyle> }) => {
  const inside = (
    <>
      {p.icon && (
        <View style={s.spot}>
          <Icon name={p.icon} />
        </View>
      )}
      <View style={{ flex: 1 }}>
        <Text style={type.label}>{p.title}</Text>
        {!!p.detail && <Text style={type.small}>{p.detail}</Text>}
      </View>
      {typeof p.value === 'string' ? <Text style={[type.label, { color: color.inkSoft }]}>{p.value}</Text> : p.value}
      {p.checked !== undefined && (
        <View style={[s.ring, p.checked && s.ringOn]}>
          {p.checked && (
            <View style={{ transform: [{ scale: 0.75 }] }}>
              <Icon name="check" />
            </View>
          )}
        </View>
      )}
    </>
  );
  const style = [s.row, p.icon ? s.rowIcon : s.rowPlain, p.style];
  return p.onPress ? (
    <Pressable
      onPress={p.onPress}
      accessibilityRole={p.checked === undefined ? 'button' : 'checkbox'}
      accessibilityState={p.checked === undefined ? undefined : { checked: p.checked }}
      style={({ pressed }) => [style, pressed && { opacity: 0.65 }]}
    >
      {inside}
    </Pressable>
  ) : (
    <View style={style}>{inside}</View>
  );
};

export const Page = (p: { title: string; onBack: () => void; right?: ReactNode; refresh?: { busy: boolean; run: () => void }; footer?: ReactNode; children: ReactNode }) => (
  <View style={{ flex: 1 }}>
    <View style={s.bar}>
      <IconButton icon="back" label="Back" onPress={p.onBack} />
      {p.right}
    </View>
    <ScrollView
      style={{ flex: 1 }}
      contentContainerStyle={s.list}
      keyboardShouldPersistTaps="handled"
      refreshControl={p.refresh ? <RefreshControl refreshing={p.refresh.busy} onRefresh={p.refresh.run} tintColor={color.ink} /> : undefined}
    >
      <Text style={[type.headline, s.title]} accessibilityRole="header">
        {p.title}
      </Text>
      {p.children}
    </ScrollView>
    {p.footer && <View style={s.footer}>{p.footer}</View>}
  </View>
);

const s = StyleSheet.create({
  bar: { flexDirection: 'row', justifyContent: 'space-between', paddingHorizontal: 20, paddingTop: 10, paddingBottom: 4 },
  list: { flexGrow: 1, paddingHorizontal: 20, paddingBottom: 28, gap: 8 },
  title: { paddingHorizontal: 8, paddingTop: 14, paddingBottom: 8 },
  footer: { paddingHorizontal: 20, paddingBottom: 14 },
  round: { borderRadius: 999, alignItems: 'center', justifyContent: 'center' },
  big: { backgroundColor: color.ink, borderRadius: 32, minHeight: 64, alignItems: 'center', justifyContent: 'center', paddingHorizontal: 20 },
  row: { flexDirection: 'row', alignItems: 'center', backgroundColor: color.paper, borderRadius: 24, gap: 14 },
  rowIcon: { paddingVertical: 12, paddingLeft: 12, paddingRight: 16 },
  rowPlain: { paddingVertical: 17, paddingHorizontal: 20, minHeight: 56 },
  ring: { width: 28, height: 28, borderRadius: 14, borderWidth: 2.2, borderColor: color.ink, alignItems: 'center', justifyContent: 'center' },
  ringOn: { borderWidth: 0, backgroundColor: color.button },
  spot: { width: 44, height: 44, borderRadius: 22, backgroundColor: color.page, alignItems: 'center', justifyContent: 'center' },
});

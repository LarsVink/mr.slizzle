import { FlexWidget, SvgWidget, TextWidget, type WidgetInfo } from 'react-native-android-widget';
import type { Task } from './api';
import { color as theme, font } from './theme';

/** How the widget on the home screen looks. Android draws it as a picture, so it has its own building blocks. */

export type Shown =
  | { is: 'tasks'; tasks: Task[]; note?: string }
  /** Everything checked off, or nothing on the list. */
  | { is: 'finished' | 'empty' }
  /** Not signed in, or no connection yet and nothing to show from before. */
  | { is: 'out' | 'lost' };

const color = theme as Record<keyof typeof theme, `#${string}`>;
const ROW = 48;
const CARD = 84;
const TALLEST = 124; // more room than this doesn't make the first task any clearer
const PAD = 10;
const MOST = 1.3; // larger letters than this don't fit in a widget

// The resting face of Face.tsx.
const eye = (x: number) => `<g transform="translate(${x} 72)">
<rect width="66" height="78" rx="33" fill="${color.eye}"/><circle cx="33" cy="47" r="16" fill="${color.pupil}"/>
<path d="M0 33A33 33 0 0 1 66 33V36H0Z" fill="${color.lid}"/></g>`;
const FACE = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 264 280"><circle cx="132" cy="148" r="132" fill="${color.buttonEdge}"/>
<circle cx="132" cy="132" r="132" fill="${color.button}"/>${eye(58)}${eye(140)}<rect x="110" y="170" width="44" height="7" rx="3.5" fill="${color.mouth}"/></svg>`;
const RING = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40"><circle cx="20" cy="20" r="18.5" fill="none" stroke="${color.ink}" stroke-width="2.8"/></svg>`;
const CHECKED = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40"><circle cx="20" cy="20" r="20" fill="${color.button}"/>
<path d="M12 20.5L18 26.5L29 14.5" fill="none" stroke="${color.ink}" stroke-width="3.4" stroke-linecap="round" stroke-linejoin="round"/></svg>`;

const go = (where: 'today' | 'talk' | 'app') =>
  where === 'app' ? { clickAction: 'OPEN_APP' } : { clickAction: 'OPEN_URI', clickActionData: { uri: `mrslizzle-widget://${where}` } };

const Face = ({ size, to = 'talk' }: { size: number; to?: 'talk' | 'app' }) => (
  <FlexWidget {...go(to)} accessibilityLabel="Talk to Mr. Slizzle" style={{ width: size + 12, height: size + 12, alignItems: 'center', justifyContent: 'center', borderRadius: (size + 12) / 2 }}>
    <SvgWidget svg={FACE} style={{ width: size, height: Math.round((size * 280) / 264) }} />
  </FlexWidget>
);

const Ring = ({ task, size, box }: { task: Task; size: number; box: number }) => (
  <FlexWidget
    {...(task.done ? {} : { clickAction: 'done', clickActionData: { id: task.id }, accessibilityLabel: `Check off: ${task.title}` })}
    style={{ width: box, height: box, alignItems: 'center', justifyContent: 'center', borderRadius: box / 2 }}
  >
    <SvgWidget svg={task.done ? CHECKED : RING} style={{ width: size, height: size }} />
  </FlexWidget>
);

export function TaskWidget({ shown, info }: { shown: Shown; info: WidgetInfo }) {
  const { width, height } = info;
  const bigger = Math.min(MOST, info.screenInfo.fontScale);
  const wide = width >= 230;
  const tight = wide && width < 300;
  const low = height < CARD + 2 * PAD;
  const big = Math.round(Math.max(48, Math.min(112, (wide ? height : width) * (tight ? 0.36 : 0.5)))); // his face, when there is nothing to do

  const Words = (p: { text: string; detail?: string; first?: boolean; done?: boolean; lines?: number; more?: number }) => (
    <FlexWidget style={{ width: 'match_parent', flexDirection: 'column', justifyContent: 'center' }}>
      <TextWidget
        text={p.text}
        maxLines={p.lines ?? 1}
        truncate="END"
        allowFontScaling={false}
        style={{ fontFamily: p.first ? font.bold : font.semibold, fontSize: (p.first ? 18 : 15) * bigger, color: p.done ? color.inkSoft : color.ink }}
      />
      {!!p.detail && <TextWidget text={p.detail} maxLines={p.more ?? 1} truncate="END" allowFontScaling={false} style={{ fontFamily: font.medium, fontSize: 14 * bigger, color: color.inkSoft, marginTop: 1 }} />}
    </FlexWidget>
  );
  const root = { width: 'match_parent', height: 'match_parent', backgroundColor: color.page, borderRadius: 28, padding: PAD } as const;

  if (shown.is !== 'tasks') {
    const [text, detail] = {
      finished: ['That was the lot.', "Go and do nothing. I'll supervise."],
      empty: ['Nothing on it.', 'Tap to add something.'],
      out: ["We haven't met yet.", 'Tap to begin.'],
      lost: ["I can't reach my server.", 'Tap to try again.'],
    }[shown.is];
    return (
      <FlexWidget style={{ ...root, flexDirection: wide ? 'row' : 'column', alignItems: 'center', justifyContent: 'center' }}>
        <FlexWidget {...go(shown.is === 'out' ? 'app' : 'today')} accessibilityLabel={`${text} ${detail}`} style={{ flex: 1, ...(wide ? { height: 'match_parent' } : { width: 'match_parent' }), justifyContent: 'center', paddingHorizontal: 10, borderRadius: 22 }}>
          <Words first text={text} detail={low && !wide ? '' : detail} lines={2} more={low ? 1 : 2} />
        </FlexWidget>
        <Face size={low ? 48 : big} to={shown.is === 'out' ? 'app' : 'talk'} />
      </FlexWidget>
    );
  }

  const [first, ...others] = shown.tasks;
  const open = (task: Task) => ({ ...go('today'), accessibilityLabel: `${task.title}. Open today's list` });
  const detail = shown.note || first.detail;

  if (!wide)
    return (
      <FlexWidget style={{ ...root, flexDirection: 'column' }}>
        <FlexWidget {...open(first)} style={{ flex: 1, width: 'match_parent', justifyContent: 'center', paddingHorizontal: 8, borderRadius: 18 }}>
          <Words first text={first.title} detail={height >= 150 ? detail : ''} done={first.done} lines={height >= 150 ? 3 : 1} more={height >= 200 ? 2 : 1} />
        </FlexWidget>
        <FlexWidget style={{ width: 'match_parent', flexDirection: 'row', alignItems: 'center' }}>
          <Ring task={first} size={38} box={52} />
          <FlexWidget style={{ flex: 1, height: 1 }} />
          <Face size={46} />
        </FlexWidget>
      </FlexWidget>
    );

  const inside = height - 2 * PAD;
  const rest = others.slice(0, Math.max(0, Math.floor((inside - CARD) / ROW)));
  const top = Math.min(TALLEST, inside - rest.length * ROW);
  return (
    <FlexWidget style={{ ...root, flexDirection: 'column', justifyContent: 'center' }}>
      <FlexWidget style={{ width: 'match_parent', height: top, flexDirection: 'row', alignItems: 'center' }}>
        <FlexWidget style={{ flex: 1, height: 'match_parent', flexDirection: 'row', alignItems: 'center', backgroundColor: color.paper, borderRadius: 22, paddingLeft: 4, paddingRight: 12 }}>
          <Ring task={first} size={36} box={54} />
          <FlexWidget {...open(first)} style={{ flex: 1, height: 'match_parent', justifyContent: 'center', paddingLeft: 4 }}>
            <Words first text={first.title} detail={low || (tight && !shown.note) ? '' : detail} done={first.done} lines={tight && !low && !shown.note ? 3 : 2} />
          </FlexWidget>
        </FlexWidget>
        <FlexWidget style={{ width: 6, height: 1 }} />
        <Face size={low || tight ? 48 : Math.min(84, top - 24)} />
      </FlexWidget>
      {rest.map((task) => (
        <FlexWidget key={task.id} style={{ width: 'match_parent', height: ROW, flexDirection: 'row', alignItems: 'center', paddingLeft: 7 }}>
          <Ring task={task} size={26} box={ROW} />
          <FlexWidget {...open(task)} style={{ flex: 1, height: 'match_parent', justifyContent: 'center', paddingLeft: 7, paddingRight: 10 }}>
            <Words text={task.title} done={task.done} />
          </FlexWidget>
        </FlexWidget>
      ))}
    </FlexWidget>
  );
}

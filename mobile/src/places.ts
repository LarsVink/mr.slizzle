import * as Location from 'expo-location';
import * as TaskManager from 'expo-task-manager';
import { Platform } from 'react-native';
import { getPlaces, markPlaceReady, NotConnected, removePlace, sendPlaceEvent, ServerError, type Place } from './api';
import { read, write } from './storage';

/**
 * Places he notices, such as the gym. Where they are is only kept here, on the phone: Android or iOS
 * compares its own location with them, also when the app is closed, and the server only gets
 * "arrived" or "left".
 */

const TASK = 'places';
const SPOTS = 'spots';
const QUEUE = 'place-events';
const RADIUS = 150; // in meters; phones are not reliable below 100
const VAGUE = 100;
const FIND_TIME = 30_000;
const supported = Platform.OS !== 'web'; // the web version is only for trying out the screens

type Spot = { id: number; latitude: number; longitude: number };
type Event = { id: number; event: 'arrived' | 'left'; at: string };

const load = async <T,>(key: string): Promise<T[]> => {
  try {
    return JSON.parse((await read(key)) ?? '[]') as T[];
  } catch {
    return [];
  }
};

// One thing at a time: an event can come in while the app is sending or saving.
let line: Promise<unknown> = Promise.resolve();
function inOrder<T>(job: () => Promise<T>): Promise<T> {
  const next = line.then(job, job);
  line = next.catch(() => {});
  return next;
}

/** Report what happened, oldest first. Without a connection it waits for the next try. */
async function sendEvents(): Promise<void> {
  let queue = await load<Event>(QUEUE);
  while (queue.length) {
    const [event, ...rest] = queue;
    try {
      await sendPlaceEvent(event.id, event.event, event.at);
      queue = rest;
    } catch (error) {
      if (error instanceof NotConnected) queue = [];
      else if (error instanceof ServerError && error.status < 500) queue = rest; // that place is gone
      else return;
    }
    await write(QUEUE, queue.length ? JSON.stringify(queue) : null);
  }
}

if (supported) {
  TaskManager.defineTask<{ eventType: Location.GeofencingEventType; region: Location.LocationRegion }>(TASK, async ({ data, error }) => {
    const id = Number(data?.region?.identifier);
    if (error || !id) return;
    const event: Event = { id, event: data.eventType === Location.GeofencingEventType.Enter ? 'arrived' : 'left', at: new Date().toISOString() };
    await inOrder(async () => {
      await write(QUEUE, JSON.stringify([...(await load<Event>(QUEUE)), event].slice(-20)));
      await sendEvents();
    });
  });
}

async function watch(spots: Spot[]): Promise<void> {
  if (!supported) return;
  if (!spots.length) {
    // Not stopGeofencingAsync, which fails when the location permission was taken away.
    if (await TaskManager.isTaskRegisteredAsync(TASK)) await TaskManager.unregisterTaskAsync(TASK);
    return;
  }
  if (!(await Location.getBackgroundPermissionsAsync()).granted) return;
  await Location.startGeofencingAsync(
    TASK,
    spots.map((spot) => ({ identifier: String(spot.id), latitude: spot.latitude, longitude: spot.longitude, radius: RADIUS, notifyOnEnter: true, notifyOnExit: true })),
  );
}

let watching = false; // started again once per app start, because Android forgets places when location was switched off

/** Bring phone and server together. Returns the places that still need to know where they are. */
export const syncPlaces = (): Promise<Place[]> =>
  inOrder(async () => {
    const places = await getPlaces();
    const old = await load<Spot>(SPOTS);
    const spots = old.filter((spot) => places.some((place) => place.id === spot.id));
    if (spots.length !== old.length) await write(SPOTS, spots.length ? JSON.stringify(spots) : null);
    if (!watching || spots.length !== old.length) {
      await watch(spots);
      watching = true;
    }
    await sendEvents();
    return places.filter((place) => !place.ready || !spots.some((spot) => spot.id === place.id));
  });

/** A problem that only the phone's settings can fix. */
export class NeedsPermission extends Error {}

async function findHere(): Promise<Location.LocationObject> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const tooLong = new Promise<never>((_, reject) => {
    timer = setTimeout(() => reject(new Error('timeout')), FIND_TIME);
  });
  try {
    return await Promise.race([Location.getCurrentPositionAsync({ accuracy: Location.Accuracy.Highest }), tooLong]);
  } catch {
    throw new Error("I can't find this spot yet. Go near a window or the door and try again.");
  } finally {
    clearTimeout(timer);
  }
}

/** Remember that `place` is here. Asks for permission first; throws a message to show when it can't. */
export async function saveSpot(place: Place): Promise<void> {
  if (supported && !(await Location.hasServicesEnabledAsync())) throw new Error('Location is switched off on this phone. Turn it on and try again.');
  const here = await Location.requestForegroundPermissionsAsync();
  if (!here.granted) throw new NeedsPermission("I can't find this spot without location. You can allow it in your phone's settings.");
  if (here.android?.accuracy === 'coarse') throw new NeedsPermission('Your phone only gives me a rough area. Switch on "Use precise location" in its settings.');
  if (supported && !(await Location.requestBackgroundPermissionsAsync()).granted) {
    throw new NeedsPermission('It only works with location set to "Allow all the time". You can choose that in your phone\'s settings.');
  }
  if (Platform.OS === 'android') {
    // Asks to turn on Google's "Location Accuracy" if it is off. Android doesn't watch places without it.
    await Location.enableNetworkProviderAsync().catch(() => {
      throw new Error('Your phone can only notice places with its "Location Accuracy" on. Try again and choose "Turn on".');
    });
  }
  const { coords } = await findHere();
  if ((coords.accuracy ?? 0) > VAGUE) throw new Error("I can't pin this spot well enough yet. Try again near a window or the door.");
  await markPlaceReady(place.id);
  await inOrder(async () => {
    const others = (await load<Spot>(SPOTS)).filter((spot) => spot.id !== place.id);
    const spots = [...others, { id: place.id, latitude: coords.latitude, longitude: coords.longitude }];
    await write(SPOTS, JSON.stringify(spots));
    await watch(spots);
  });
}

export const dropPlace = async (id: number): Promise<void> => {
  await removePlace(id);
  await syncPlaces();
};

/** For Settings: what he notices, and whether the phone lets him. */
export async function placeStatus(): Promise<{ places: Place[]; allowed: boolean }> {
  const places = await getPlaces();
  return { places, allowed: !supported || (await Location.getBackgroundPermissionsAsync()).granted };
}

/** When someone signs out, nothing about their places stays behind. */
export const clearPlaces = (): Promise<void> =>
  inOrder(async () => {
    await write(SPOTS, null);
    await write(QUEUE, null);
    watching = false;
    await watch([]);
  });

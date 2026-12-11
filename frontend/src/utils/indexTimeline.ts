export interface TimelineTick {
  label: string;
  ratio: number; // 0..1 along X axis
}

export interface TimelinePoint {
  price: number;
  ratio: number; // 0..1 along X axis
  timeLabel: string | null; // e.g. "09:35"
}

export interface IndexTimelineLayout {
  isTwTimeline: boolean;
  ticks: TimelineTick[];
  points: TimelinePoint[];
}

const TW_SPOT_CODES = new Set(['IX0001', 'IX0043']);

/** 將 Unix 秒數轉為台北時間當日分鐘數 (0..1439) 與 HH:MM 字串 */
function toTaipeiTime(epochSec: number): { mins: number; label: string } {
  const twSec = Math.floor(epochSec) + 8 * 3600;
  const daySec = ((twSec % 86400) + 86400) % 86400;
  const hh = Math.floor(daySec / 3600);
  const mm = Math.floor((daySec % 3600) / 60);
  return {
    mins: hh * 60 + mm,
    label: `${String(hh).padStart(2, '0')}:${String(mm).padStart(2, '0')}`,
  };
}

function getCurrentTaipeiMinutes(): number {
  return toTaipeiTime(Math.floor(Date.now() / 1000)).mins;
}

function clamp01(v: number): number {
  return Math.max(0, Math.min(1, v));
}

function buildSpotTicks(): TimelineTick[] {
  // 09:00 (540m) ~ 13:30 (810m), span = 270m
  return [
    { label: '09', ratio: 0 },
    { label: '10', ratio: 60 / 270 },
    { label: '11', ratio: 120 / 270 },
    { label: '12', ratio: 180 / 270 },
    { label: '13', ratio: 240 / 270 },
  ];
}

function buildTxfNightTicks(): TimelineTick[] {
  // 15:00 ~ 05:00 (840m)
  const hours = [
    { label: '15', offset: 0 },
    { label: '17', offset: 120 },
    { label: '19', offset: 240 },
    { label: '21', offset: 360 },
    { label: '23', offset: 480 },
    { label: '01', offset: 600 },
    { label: '03', offset: 720 },
    { label: '05', offset: 840 },
  ];
  return hours.map((h) => ({ label: h.label, ratio: h.offset / 840 }));
}

function buildTxfDayTicks(): TimelineTick[] {
  // 08:45 (525m) ~ 13:45 (825m), span = 300m
  const hours = [
    { label: '09', offset: 15 },
    { label: '10', offset: 75 },
    { label: '11', offset: 135 },
    { label: '12', offset: 195 },
    { label: '13', offset: 255 },
  ];
  return hours.map((h) => ({ label: h.label, ratio: h.offset / 300 }));
}

function buildTxfFullTicks(): TimelineTick[] {
  // 15:00 ~ 05:00 (840m) + 08:45 ~ 13:45 (300m) = 1140m
  const hours = [
    { label: '15', offset: 0 },
    { label: '19', offset: 240 },
    { label: '23', offset: 480 },
    { label: '03', offset: 720 },
    { label: '09', offset: 855 },
    { label: '11', offset: 975 },
    { label: '13', offset: 1095 },
  ];
  return hours.map((h) => ({ label: h.label, ratio: h.offset / 1140 }));
}

export function buildIndexTimelineLayout(
  code: string | undefined,
  points: number[],
  pointTimestamps?: number[]
): IndexTimelineLayout {
  const total = points.length;
  const hasTimestamps =
    Array.isArray(pointTimestamps) &&
    pointTimestamps.length === total &&
    total > 0 &&
    pointTimestamps.every((t) => typeof t === 'number' && Number.isFinite(t) && t > 0);

  const isSpot = code ? TW_SPOT_CODES.has(code) : false;
  const isTxf = code === 'WTX&';

  if (!isSpot && !isTxf) {
    return {
      isTwTimeline: false,
      ticks: [],
      points: points.map((price, i) => ({
        price,
        ratio: total > 1 ? i / (total - 1) : 0.5,
        timeLabel: hasTimestamps ? toTaipeiTime(pointTimestamps![i]).label : null,
      })),
    };
  }

  if (isSpot) {
    const ticks = buildSpotTicks();
    const nowMins = getCurrentTaipeiMinutes();
    const fallbackEndRatio = nowMins >= 540 && nowMins < 810 ? clamp01((nowMins - 540) / 270) : 1;
    return {
      isTwTimeline: true,
      ticks,
      points: points.map((price, i) => {
        if (hasTimestamps) {
          const { mins, label } = toTaipeiTime(pointTimestamps![i]);
          return {
            price,
            ratio: clamp01((mins - 540) / 270),
            timeLabel: label,
          };
        }
        const baseRatio = total > 1 ? i / (total - 1) : 0.5;
        return {
          price,
          ratio: baseRatio * fallbackEndRatio,
          timeLabel: null,
        };
      }),
    };
  }

  // 台指近（全） WTX&
  let mode: 'night' | 'day' | 'full' = 'night';
  if (hasTimestamps) {
    let hasNight = false;
    let hasDay = false;
    for (const ts of pointTimestamps!) {
      const { mins } = toTaipeiTime(ts);
      if (mins >= 900 || mins <= 300) hasNight = true;
      else if (mins >= 525 && mins <= 825) hasDay = true;
    }
    if (hasNight && hasDay) mode = 'full';
    else if (hasDay) mode = 'day';
    else mode = 'night';
  } else {
    const nowMins = getCurrentTaipeiMinutes();
    mode = nowMins >= 525 && nowMins < 900 ? 'day' : 'night';
  }

  const ticks =
    mode === 'full'
      ? buildTxfFullTicks()
      : mode === 'day'
        ? buildTxfDayTicks()
        : buildTxfNightTicks();

  const nowMins = getCurrentTaipeiMinutes();
  let fallbackEndRatio = 1;
  if (!hasTimestamps) {
    if (mode === 'night' && (nowMins >= 900 || nowMins <= 300)) {
      const offset = nowMins >= 900 ? nowMins - 900 : nowMins + 540;
      fallbackEndRatio = clamp01(offset / 840);
    } else if (mode === 'day' && nowMins >= 525 && nowMins <= 825) {
      fallbackEndRatio = clamp01((nowMins - 525) / 300);
    }
  }

  return {
    isTwTimeline: true,
    ticks,
    points: points.map((price, i) => {
      if (!hasTimestamps) {
        const baseRatio = total > 1 ? i / (total - 1) : 0.5;
        return {
          price,
          ratio: baseRatio * fallbackEndRatio,
          timeLabel: null,
        };
      }
      const { mins, label } = toTaipeiTime(pointTimestamps![i]);
      let ratio = 0;
      if (mode === 'night') {
        const offset = mins >= 900 ? mins - 900 : mins + 540;
        ratio = clamp01(offset / 840);
      } else if (mode === 'day') {
        ratio = clamp01((mins - 525) / 300);
      } else {
        let offset = 0;
        if (mins >= 900) offset = mins - 900;
        else if (mins <= 300) offset = mins + 540;
        else offset = 840 + Math.max(0, mins - 525);
        ratio = clamp01(offset / 1140);
      }
      return { price, ratio, timeLabel: label };
    }),
  };
}

"use client";

import * as React from "react";
import { motion } from "motion/react";
import { Mic, Pause, Play } from "lucide-react";
import { cn } from "@/lib/utils";

export interface VoiceMemoCardProps {
  durationSeconds?: number;
  transcription: string;
  waveformHeights?: number[];
  className?: string;
}

const DEFAULT_WAVEFORM = [4, 8, 12, 7, 14, 9, 5, 11, 13, 6, 9, 5];

export function VoiceMemoCard({
  durationSeconds = 14,
  transcription,
  waveformHeights = DEFAULT_WAVEFORM,
  className,
}: VoiceMemoCardProps) {
  const [isPlaying, setIsPlaying] = React.useState(false);
  const [elapsed, setElapsed] = React.useState(0);

  React.useEffect(() => {
    setIsPlaying(false);
    setElapsed(0);
  }, [transcription]);

  React.useEffect(() => {
    if (!isPlaying) return;
    const timer = window.setInterval(() => {
      setElapsed((prev) => {
        if (prev + 1 >= durationSeconds) {
          setIsPlaying(false);
          return 0;
        }
        return prev + 1;
      });
    }, 1000);
    return () => window.clearInterval(timer);
  }, [isPlaying, durationSeconds]);

  const progress = durationSeconds > 0 ? elapsed / durationSeconds : 0;
  const remaining = Math.max(0, durationSeconds - elapsed);
  const formattedTime = `0:${String(remaining).padStart(2, "0")}`;

  return (
    <div
      className={cn(
        "ml-auto max-w-[94%] imessage-blue text-white rounded-2xl rounded-br-sm px-3.5 py-2.5 text-xs shadow-xs",
        className
      )}
    >
      <div className="flex items-center gap-2">
        <button
          type="button"
          onClick={() => setIsPlaying((prev) => !prev)}
          aria-label={isPlaying ? "Pause voice note preview" : "Play voice note preview"}
          className="h-6 w-6 rounded-full bg-white/20 hover:bg-white/30 inline-flex items-center justify-center shrink-0 transition cursor-pointer"
        >
          {isPlaying ? (
            <Pause className="w-3 h-3 fill-white text-white" />
          ) : (
            <Play className="w-3 h-3 fill-white text-white ml-0.5" />
          )}
        </button>

        <div className="flex items-center gap-0.5 flex-1 h-4" aria-hidden="true">
          {waveformHeights.map((h, i) => {
            const barRatio = i / waveformHeights.length;
            const active = isPlaying && barRatio <= progress;
            return (
              <motion.span
                key={i}
                animate={
                  isPlaying
                    ? {
                        height: [h, Math.max(4, Math.min(15, h + (i % 2 === 0 ? 3 : -3))), h],
                        opacity: active ? 1 : 0.72,
                      }
                    : { height: h, opacity: 0.9 }
                }
                transition={
                  isPlaying
                    ? {
                        duration: 0.55,
                        repeat: Infinity,
                        delay: i * 0.04,
                      }
                    : { duration: 0.2 }
                }
                style={{ height: `${h}px` }}
                className="w-1 rounded-full bg-white"
              />
            );
          })}
        </div>

        <span className="inline-flex items-center gap-1 font-mono text-[10px] tabular-nums shrink-0">
          <Mic className="w-3 h-3 opacity-85" />
          {formattedTime}
        </span>
      </div>

      <div className="text-[11px] text-white/95 mt-1.5 leading-snug">{transcription}</div>
    </div>
  );
}

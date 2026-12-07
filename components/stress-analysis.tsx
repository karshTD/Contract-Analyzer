"use client";

import { motion } from "framer-motion";
import { Activity } from "lucide-react";
import { cn } from "@/lib/utils";
import type { StressAnalysisItem } from "@/lib/api";

interface StressAnalysisProps {
  items: StressAnalysisItem[];
}

/**
 * Renders the `stress_analysis` array from a complete /status response:
 * [{ clause, stress_level, stress_probability, risk_flag }]
 */
export function StressAnalysis({ items }: StressAnalysisProps) {
  if (items.length === 0) return null;

  return (
    <div className="rounded-2xl border border-white/10 bg-white/5 p-6 backdrop-blur-sm">
      <div className="flex items-center gap-2 mb-4 pb-3 border-b border-white/10">
        <span className="text-slate-400">
          <Activity className="h-4 w-4" />
        </span>
        <h3 className="text-base font-semibold tracking-wide text-white uppercase">
          Personal Stress Prediction
        </h3>
      </div>
      <div className="space-y-3">
        {items.map((item, i) => {
          const high =
            item.risk_flag || item.stress_level.toLowerCase() === "high";
          const pct = Math.round((item.stress_probability ?? 0) * 100);
          return (
            <motion.div
              key={i}
              initial={{ opacity: 0, x: -10 }}
              animate={{ opacity: 1, x: 0 }}
              transition={{ delay: 0.1 + i * 0.08, duration: 0.35 }}
              className={cn(
                "rounded-xl border border-l-4 border-white/10 bg-white/5 p-4",
                high ? "border-l-red-500" : "border-l-green-500"
              )}
            >
              <div className="flex items-center justify-between gap-3 mb-2">
                <span
                  className={cn(
                    "shrink-0 rounded-full px-2.5 py-0.5 text-[10px] font-bold tracking-widest uppercase border",
                    high
                      ? "bg-red-500/20 text-red-400 border-red-500/40"
                      : "bg-green-500/20 text-green-400 border-green-500/40"
                  )}
                >
                  {item.stress_level} stress · {pct}%
                </span>
              </div>
              <p className="text-sm leading-relaxed text-slate-300 font-mono">
                {item.clause}
              </p>
            </motion.div>
          );
        })}
      </div>
    </div>
  );
}

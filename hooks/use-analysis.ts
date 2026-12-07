"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { getStatus, ApiError, type TaskStatus } from "@/lib/api";

/** The 6 pipeline stages, mirroring the Flask backend's STAGE_NAMES. */
export const ANALYSIS_STAGES: { stage: number; name: string }[] = [
  { stage: 1, name: "Uploading Document" },
  { stage: 2, name: "Extracting Text" },
  { stage: 3, name: "Analyzing Clauses" },
  { stage: 4, name: "Matching Complaints" },
  { stage: 5, name: "Generating Risk Report" },
  { stage: 6, name: "Finalizing Analysis" },
];

/**
 * useAnalysis — polls /status/<taskId> until the task finishes.
 *
 * Error model (matches Flask's /status contract):
 * - status.status === "failed"  → terminal backend failure. Polling stops;
 *   the page should surface `status.message`.
 * - fetch/network error         → transient. Polling continues with backoff;
 *   `error` is only set while we have NO status data yet, so a single
 *   network blip never hides an in-progress analysis.
 */
export function useAnalysis(taskId: string) {
  const [status, setStatus] = useState<TaskStatus | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const hasData = useRef(false);
  const stopped = useRef(false);

  const poll = useCallback(async () => {
    if (stopped.current) return;
    try {
      const data = await getStatus(taskId);
      if (stopped.current) return;
      hasData.current = true;
      setStatus(data);
      setError(null);

      const done = data.status === "complete" || data.status === "failed";
      if (!done) {
        timer.current = setTimeout(poll, 2000); // poll every 2s
      }
    } catch (err) {
      if (stopped.current) return;
      // Transient failure: keep retrying, but only surface the message
      // while we have nothing to show yet.
      if (!hasData.current) {
        setError(err instanceof ApiError ? err.message : "Failed to load analysis.");
      }
      timer.current = setTimeout(poll, 4000);
    } finally {
      if (!stopped.current) setIsLoading(false);
    }
  }, [taskId]);

  useEffect(() => {
    stopped.current = false;
    hasData.current = false;
    setStatus(null);
    setError(null);
    if (!taskId) {
      setError("Missing analysis id.");
      setIsLoading(false);
      return;
    }
    setIsLoading(true);
    poll();
    return () => {
      stopped.current = true;
      if (timer.current) clearTimeout(timer.current);
    };
  }, [poll, taskId]);

  const refetch = useCallback(() => {
    if (timer.current) clearTimeout(timer.current);
    stopped.current = false;
    setIsLoading(true);
    setError(null);
    poll();
  }, [poll]);

  return { status, isLoading, error, refetch };
}

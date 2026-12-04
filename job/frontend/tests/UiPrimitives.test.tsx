import { act, fireEvent, render, screen } from "@testing-library/react";
import { MotionConfig } from "motion/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AnimatedGroup } from "@/components/ui/animated-group";
import { AnimatedNumber } from "@/components/ui/animated-number";
import { BorderTrail } from "@/components/ui/border-trail";
import { CheckKey } from "@/components/ui/check-key";
import { ContinuousTabs } from "@/components/ui/continuous-tabs";
import { CopyField } from "@/components/ui/copy-field";
import { InView } from "@/components/ui/in-view";
import { Input, Select } from "@/components/ui/input";
import { ProgressChecklist } from "@/components/ui/progress-checklist";
import { Spotlight } from "@/components/ui/spotlight";
import { StatusIndicator } from "@/components/ui/status-indicator";
import { ThinkingPill } from "@/components/ui/thinking-pill";
import { VoiceMemoCard } from "@/components/ui/voice-memo-card";

describe("UI Primitives & Micro-interactions", () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("renders AnimatedNumber with decimals, prefix/suffix, and guards non-finite or negative-zero values", () => {
    const { unmount } = render(<AnimatedNumber value={34.8} decimals={1} suffix="%" />);
    expect(screen.getByText("34.8%")).toBeInTheDocument();
    unmount();

    const { unmount: unmountNan } = render(<AnimatedNumber value={Number.NaN} prefix="$" />);
    expect(screen.getByText("$0")).toBeInTheDocument();
    unmountNan();

    render(<AnimatedNumber value={-0.01} decimals={1} />);
    expect(screen.getByText("0.0")).toBeInTheDocument();
  });

  it("renders ContinuousTabs across variants and respects disabled state", () => {
    const onFirstChange = vi.fn();
    const onSecondChange = vi.fn();

    render(
      <div>
        <ContinuousTabs
          variant="pill"
          ariaLabel="First switcher"
          value="a"
          onValueChange={onFirstChange}
          items={[
            { id: "a", label: "Alpha" },
            { id: "b", label: "Beta" },
          ]}
        />
        <ContinuousTabs
          variant="underline"
          ariaLabel="Second switcher"
          value="x"
          onValueChange={onSecondChange}
          disabled
          items={[
            { id: "x", label: "Tab X" },
            { id: "y", label: "Tab Y" },
          ]}
        />
      </div>
    );

    fireEvent.click(screen.getByRole("button", { name: "Beta" }));
    expect(onFirstChange).toHaveBeenCalledWith("b");

    fireEvent.click(screen.getByRole("button", { name: "Tab Y" }));
    expect(onSecondChange).not.toHaveBeenCalled();
  });

  it("handles CopyField click, clipboard error fallback, and reset timer", async () => {
    vi.useFakeTimers();
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText: vi.fn().mockRejectedValueOnce(new Error("Denied")) },
    });

    render(<CopyField value="K9M4P2" label="Copy code" />);
    expect(screen.getByText("K9M4P2")).toBeInTheDocument();

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /Copy code K9M4P2/i }));
    });
    expect(screen.getByText("Copied")).toBeInTheDocument();

    act(() => {
      vi.advanceTimersByTime(2000);
    });
    expect(screen.getByText("Copy code")).toBeInTheDocument();
  });

  it("toggles CheckKey checkbox and respects disabled flag", () => {
    const onCheckedChange = vi.fn();
    const { rerender } = render(
      <CheckKey checked={false} onCheckedChange={onCheckedChange} label="Include calendar" />
    );

    const checkbox = screen.getByRole("checkbox", { name: /Include calendar/i });
    expect(checkbox).not.toBeChecked();
    fireEvent.click(checkbox);
    expect(onCheckedChange).toHaveBeenCalledWith(true);

    rerender(
      <CheckKey checked={true} disabled onCheckedChange={onCheckedChange} label="Include calendar" />
    );
    expect(screen.getByRole("checkbox", { name: /Include calendar/i })).toBeDisabled();
  });

  it("cycles ThinkingPill stages, resets on steps change, and handles empty or zero-interval steps gracefully", () => {
    const { container, rerender } = render(
      <ThinkingPill steps={["Step One", "Step Two"]} intervalMs={10000} />
    );
    expect(screen.getByText("Step One")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button"));
    expect(screen.getByText("Step Two")).toBeInTheDocument();

    rerender(<ThinkingPill steps={["Next One", "Next One"]} intervalMs={0} />);
    expect(screen.getByText("Next One")).toBeInTheDocument();

    rerender(<ThinkingPill steps={[]} />);
    expect(container.firstChild).toBeNull();
  });

  it("clamps ProgressChecklist percentages and renders checklist items", () => {
    render(
      <ProgressChecklist
        completionPct={140}
        statusLabel="Ready"
        items={[
          { id: "1", label: "Proof links", done: true },
          { id: "2", label: "Email sign-off", done: false },
        ]}
      />
    );
    expect(screen.getByText("100%")).toBeInTheDocument();
    expect(screen.getByText("Proof links")).toBeInTheDocument();
    expect(screen.getByText("Email sign-off")).toBeInTheDocument();
  });

  it("plays VoiceMemoCard waveform, formats durations >= 60s, disables 0s playback, and resets on change", () => {
    vi.useFakeTimers();
    const { rerender } = render(
      <VoiceMemoCard durationSeconds={75} transcription="Keep emails under 4 lines." />
    );
    expect(screen.getByText("1:15")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Play voice note preview/i }));
    act(() => {
      vi.advanceTimersByTime(2000);
    });
    expect(screen.getByText("1:13")).toBeInTheDocument();

    rerender(<VoiceMemoCard durationSeconds={0} transcription="Lead with 48% metric." />);
    expect(screen.getByText("0:00")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Play voice note preview/i })).toBeDisabled();
  });

  it("renders StatusIndicator, InView, AnimatedGroup, BorderTrail, and Spotlight safely including reduced motion", () => {
    const { unmount } = render(
      <InView>
        <AnimatedGroup>
          <div className="relative">
            <Spotlight />
            <BorderTrail />
            <StatusIndicator state="active" label="Live" />
          </div>
        </AnimatedGroup>
      </InView>
    );
    expect(screen.getByText("Live")).toBeInTheDocument();
    unmount();

    const { container } = render(
      <MotionConfig reducedMotion="always">
        <div className="relative">
          <BorderTrail />
        </div>
      </MotionConfig>
    );
    expect(container.querySelector('[aria-hidden="true"]')?.children.length).toBe(0);
  });

  it("applies mobile zoom-safe typography and touch-friendly scroll containers", () => {
    render(
      <div>
        <Input aria-label="Mobile input" placeholder="Email" />
        <Select aria-label="Mobile select">
          <option value="all">All</option>
        </Select>
        <ContinuousTabs
          variant="underline"
          ariaLabel="Responsive tabs"
          value="one"
          onValueChange={() => undefined}
          items={[
            { id: "one", label: "Overview" },
            { id: "two", label: "Analytics" },
          ]}
        />
      </div>
    );

    const inputEl = screen.getByLabelText("Mobile input");
    const selectEl = screen.getByLabelText("Mobile select");
    const navEl = screen.getByRole("navigation", { name: "Responsive tabs" });
    expect(inputEl.className).toContain("text-base");
    expect(inputEl.className).toContain("sm:text-sm");
    expect(selectEl.className).toContain("min-h-10");
    expect(navEl.className).toContain("no-scrollbar");
    expect(navEl.className).toContain("snap-x");
  });
});

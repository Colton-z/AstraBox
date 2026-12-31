// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react"
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from "vitest"

vi.mock("streamdown", () => ({
  Streamdown: ({ children }: { children: string }) => <div>{children}</div>,
}))
vi.mock("@streamdown/cjk", () => ({ cjk: {} }))
vi.mock("@streamdown/code", () => ({ code: {} }))
vi.mock("@streamdown/math", () => ({ math: {} }))
vi.mock("@streamdown/mermaid", () => ({ mermaid: {} }))

import { installGetAnimationsShim } from "@/test/animations"
import { Reasoning, ReasoningContent, ReasoningTrigger } from "./reasoning"

let restoreGetAnimations: (() => void) | undefined

beforeAll(() => {
  restoreGetAnimations = installGetAnimationsShim()
})

afterAll(() => {
  restoreGetAnimations?.()
})

afterEach(() => {
  cleanup()
  vi.useRealTimers()
})

describe("Reasoning controllable state", () => {
  it("toggles open/close in uncontrolled mode", () => {
    render(
      <Reasoning>
        <ReasoningTrigger />
        <ReasoningContent>Step by step plan</ReasoningContent>
      </Reasoning>
    )

    expect(screen.queryByText("Step by step plan")).toBeNull()
    const trigger = screen.getByRole("button")
    fireEvent.click(trigger)
    expect(screen.getByText("Step by step plan")).toBeTruthy()

    const panel = document.querySelector<HTMLElement>('[data-open]')
    expect(panel).toBeTruthy()

    fireEvent.click(trigger)
    expect(screen.queryByText("Step by step plan")).toBeNull()
  })

  it("respects controlled open state and calls onOpenChange", () => {
    const onOpenChange = vi.fn()
    const { rerender } = render(
      <Reasoning open={false} onOpenChange={onOpenChange}>
        <ReasoningTrigger />
        <ReasoningContent>Controlled thought</ReasoningContent>
      </Reasoning>
    )

    expect(screen.queryByText("Controlled thought")).toBeNull()
    fireEvent.click(screen.getByRole("button"))
    expect(onOpenChange).toHaveBeenCalledWith(true)
    expect(screen.queryByText("Controlled thought")).toBeNull()

    rerender(
      <Reasoning open={true} onOpenChange={onOpenChange}>
        <ReasoningTrigger />
        <ReasoningContent>Controlled thought</ReasoningContent>
      </Reasoning>
    )
    expect(screen.getByText("Controlled thought")).toBeTruthy()
  })

  it("auto-opens while streaming and auto-closes after streaming settles", () => {
    vi.useFakeTimers()
    const { rerender } = render(
      <Reasoning isStreaming>
        <ReasoningTrigger />
        <ReasoningContent>Thinking now</ReasoningContent>
      </Reasoning>
    )

    expect(screen.getByText("Thinking now")).toBeTruthy()

    rerender(
      <Reasoning isStreaming={false}>
        <ReasoningTrigger />
        <ReasoningContent>Thinking now</ReasoningContent>
      </Reasoning>
    )
    expect(screen.getByText("Thinking now")).toBeTruthy()

    act(() => {
      vi.advanceTimersByTime(1000)
    })
    expect(screen.queryByText("Thinking now")).toBeNull()
  })

  it("uses data-open/data-closed animation classes instead of Radix data-[state=*]", () => {
    render(
      <Reasoning defaultOpen>
        <ReasoningTrigger />
        <ReasoningContent>Open content</ReasoningContent>
      </Reasoning>
    )

    const content = screen.getByText("Open content").parentElement
    expect(content?.className).toContain("data-open:animate-in")
    expect(content?.className).toContain("data-closed:animate-out")
    expect(content?.className).not.toContain("data-[state=")
  })
})

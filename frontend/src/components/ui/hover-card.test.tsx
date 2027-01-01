// @vitest-environment jsdom
import { act, cleanup, fireEvent, render } from "@testing-library/react"
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from "vitest"

import { installGetAnimationsShim } from "@/test/animations"
import { HoverCard, HoverCardContent, HoverCardTrigger } from "./hover-card"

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

describe("HoverCard (@ui-sdk/react)", () => {
  it("supports root delay/closeDelay and native function render", () => {
    vi.useFakeTimers()
    render(
      <HoverCard delay={0} closeDelay={0}>
        <HoverCardTrigger render={(props) => <a {...(props as React.ComponentProps<"a">)} href="#preview" />}>
          Preview link
        </HoverCardTrigger>
        <HoverCardContent>Preview card details</HoverCardContent>
      </HoverCard>
    )

    const trigger = document.querySelector<HTMLElement>('[data-slot="hover-card-trigger"]')
    expect(trigger).toBeTruthy()
    expect(trigger?.tagName).toBe("A")
    expect(trigger?.textContent).toContain("Preview link")

    fireEvent.pointerEnter(trigger!, { pointerType: "mouse" })
    act(() => {
      vi.advanceTimersByTime(10)
    })

    const content = document.querySelector<HTMLElement>('[data-slot="hover-card-content"]')
    expect(content).toBeTruthy()
    expect(content?.textContent).toContain("Preview card details")
    expect(content?.className).toContain("max-w-[calc(100vw-2rem)]")

    fireEvent.pointerLeave(trigger!, {
      pointerType: "mouse",
      relatedTarget: document.body,
      clientX: 500,
      clientY: 500,
    })
    fireEvent.pointerMove(document, {
      pointerType: "mouse",
      clientX: 500,
      clientY: 500,
    })
    act(() => {
      vi.advanceTimersByTime(10)
    })
    expect(document.querySelector('[data-slot="hover-card-content"]')).toBeNull()
  })

  it("supports controlled open state", () => {
    render(
      <HoverCard open>
        <HoverCardTrigger href="#item">Item</HoverCardTrigger>
        <HoverCardContent>Controlled content</HoverCardContent>
      </HoverCard>
    )

    const content = document.querySelector<HTMLElement>('[data-slot="hover-card-content"]')
    expect(content).toBeTruthy()
    expect(content?.getAttribute("data-open")).not.toBeNull()
    expect(content?.textContent).toContain("Controlled content")
  })
})

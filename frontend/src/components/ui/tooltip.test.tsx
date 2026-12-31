// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react"
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from "vitest"

import { installGetAnimationsShim } from "@/test/animations"
import { Sidebar, SidebarContent, SidebarMenu, SidebarMenuButton, SidebarMenuItem, SidebarProvider } from "./sidebar"
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "./tooltip"

let restoreGetAnimations: (() => void) | undefined
let originalMatchMedia: PropertyDescriptor | undefined

beforeAll(() => {
  restoreGetAnimations = installGetAnimationsShim()
  originalMatchMedia = Object.getOwnPropertyDescriptor(window, "matchMedia")
  Object.defineProperty(window, "matchMedia", {
    configurable: true,
    writable: true,
    value: vi.fn().mockImplementation((query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })),
  })
})

afterAll(() => {
  restoreGetAnimations?.()
  if (originalMatchMedia) {
    Object.defineProperty(window, "matchMedia", originalMatchMedia)
  } else {
    delete (window as { matchMedia?: unknown }).matchMedia
  }
})

afterEach(() => {
  cleanup()
  vi.useRealTimers()
})

describe("Tooltip (@ui-sdk/react)", () => {
  it("supports native function render, preserves children and custom handlers, and shows on focus", () => {
    const onFocus = vi.fn()
    render(
      <TooltipProvider delay={0}>
        <Tooltip>
          <TooltipTrigger
            render={(props) => (
              <button
                {...(props as React.ComponentProps<"button">)}
                type="button"
                onFocus={(event) => {
                  onFocus(event)
                  if (!event.defaultPrevented) {
                    (props.onFocus as ((e: typeof event) => void) | undefined)?.(event)
                  }
                }}
              />
            )}
          >
            Info
          </TooltipTrigger>
          <TooltipContent>Helpful hint</TooltipContent>
        </Tooltip>
      </TooltipProvider>
    )

    const buttons = screen.getAllByRole("button", { name: "Info" })
    expect(buttons).toHaveLength(1)

    fireEvent.keyDown(document, { key: "Tab" })
    fireEvent.focus(buttons[0])
    expect(onFocus).toHaveBeenCalledTimes(1)
    const content = document.querySelector<HTMLElement>('[data-slot="tooltip-content"]')
    expect(content).toBeTruthy()
    expect(content?.textContent).toContain("Helpful hint")
    expect(content?.className).toContain("max-w-[min(20rem,calc(100vw-2rem))]")
  })

  it("supports controlled open state and custom collisionPadding", () => {
    const onOpenChange = vi.fn()
    render(
      <Tooltip open onOpenChange={onOpenChange}>
        <TooltipTrigger>Target</TooltipTrigger>
        <TooltipContent collisionPadding={16}>Pinned tip</TooltipContent>
      </Tooltip>
    )

    const content = document.querySelector<HTMLElement>('[data-slot="tooltip-content"]')
    expect(content).toBeTruthy()
    expect(content?.getAttribute("data-open")).not.toBeNull()
    expect(content?.textContent).toContain("Pinned tip")
  })
})

describe("SidebarMenuButton tooltip lifecycle", () => {
  it("does not mount Tooltip when the sidebar is expanded", () => {
    vi.useFakeTimers()
    render(
      <TooltipProvider delay={0}>
        <SidebarProvider defaultOpen>
          <Sidebar>
            <SidebarContent>
              <SidebarMenu>
                <SidebarMenuItem>
                  <SidebarMenuButton tooltip="Home">Home</SidebarMenuButton>
                </SidebarMenuItem>
              </SidebarMenu>
            </SidebarContent>
          </Sidebar>
        </SidebarProvider>
      </TooltipProvider>
    )

    const button = screen.getByRole("button", { name: "Home" })
    expect(button.getAttribute("aria-describedby")).toBeNull()

    fireEvent.pointerEnter(button, { pointerType: "mouse" })
    fireEvent.keyDown(document, { key: "Tab" })
    fireEvent.focus(button)
    act(() => {
      vi.advanceTimersByTime(50)
    })

    expect(document.querySelector('[data-slot="tooltip-content"]')).toBeNull()
  })

  it("mounts Tooltip when collapsed, shows on hover/focus, and closes cleanly with hidden restored", () => {
    vi.useFakeTimers()
    render(
      <TooltipProvider delay={0} closeDelay={0}>
        <SidebarProvider defaultOpen={false}>
          <Sidebar>
            <SidebarContent>
              <SidebarMenu>
                <SidebarMenuItem>
                  <SidebarMenuButton tooltip={{ children: "Home", hidden: true }}>Home</SidebarMenuButton>
                </SidebarMenuItem>
              </SidebarMenu>
            </SidebarContent>
          </Sidebar>
        </SidebarProvider>
      </TooltipProvider>
    )

    const button = screen.getByRole("button", { name: "Home" })
    fireEvent.pointerEnter(button, { pointerType: "mouse" })
    act(() => {
      vi.advanceTimersByTime(50)
    })

    const shown = document.querySelector<HTMLElement>('[data-slot="tooltip-content"]')
    expect(shown).toBeTruthy()
    expect(shown?.textContent).toContain("Home")
    expect(shown?.hasAttribute("hidden")).toBe(false)
    expect(shown?.getAttribute("data-open")).not.toBeNull()

    fireEvent.pointerLeave(button, {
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
    fireEvent.blur(button)
    act(() => {
      vi.advanceTimersByTime(50)
    })

    const after = document.querySelector<HTMLElement>('[data-slot="tooltip-content"]')
    if (after) {
      expect(after.hasAttribute("data-open")).toBe(false)
      expect(after.hasAttribute("hidden")).toBe(true)
    }
  })
})

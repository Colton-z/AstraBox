// @vitest-environment jsdom
import { useState } from "react"
import { cleanup, fireEvent, render, screen } from "@testing-library/react"
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from "vitest"

import { Button } from "@/components/ui/button"
import { installGetAnimationsShim } from "@/test/animations"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "./dialog"

let restoreGetAnimations: (() => void) | undefined

beforeAll(() => {
  restoreGetAnimations = installGetAnimationsShim()
})

afterAll(() => {
  restoreGetAnimations?.()
})

afterEach(cleanup)

describe("Dialog (@ui-sdk/react)", () => {
  it("opens via native function render without nesting buttons and composes onClick", () => {
    const triggerClick = vi.fn()
    render(
      <Dialog>
        <DialogTrigger
          render={(props) => (
            <Button
              {...(props as React.ComponentProps<typeof Button>)}
              variant="outline"
              onClick={(event) => {
                triggerClick(event)
                if (!event.defaultPrevented) {
                  (props.onClick as ((e: typeof event) => void) | undefined)?.(event)
                }
              }}
            />
          )}
        >
          Open dialog
        </DialogTrigger>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Settings</DialogTitle>
            <DialogDescription>Manage preferences</DialogDescription>
          </DialogHeader>
        </DialogContent>
      </Dialog>
    )

    const triggers = screen.getAllByRole("button", { name: "Open dialog" })
    expect(triggers).toHaveLength(1)
    expect(screen.queryByRole("dialog")).toBeNull()

    fireEvent.click(triggers[0])
    expect(triggerClick).toHaveBeenCalledTimes(1)
    const dialog = screen.getByRole("dialog")
    expect(dialog).toBeTruthy()
    expect(dialog.getAttribute("data-open")).not.toBeNull()
    expect(dialog.className).toContain("max-w-[calc(100vw-2rem)]")
    expect(dialog.className).toContain("max-h-[90dvh]")
    expect(dialog.className).toContain("overflow-y-auto")
  })

  it("renders a touch-sized close button and closes on click", () => {
    render(
      <Dialog defaultOpen>
        <DialogContent>
          <DialogTitle>Details</DialogTitle>
          <DialogDescription>Body text</DialogDescription>
        </DialogContent>
      </Dialog>
    )

    const closeBtn = screen.getByRole("button", { name: "Close" })
    expect(closeBtn.className).toContain("size-10")
    expect(closeBtn.className).toContain("sm:size-9")

    fireEvent.click(closeBtn)
    expect(screen.queryByRole("dialog")).toBeNull()
  })

  it("supports showCloseButton=false and DialogFooter showCloseButton", () => {
    render(
      <Dialog defaultOpen>
        <DialogContent showCloseButton={false}>
          <DialogTitle>Footer close</DialogTitle>
          <DialogFooter showCloseButton />
        </DialogContent>
      </Dialog>
    )

    const closeButtons = screen.getAllByRole("button", { name: "Close" })
    expect(closeButtons).toHaveLength(1)
    fireEvent.click(closeButtons[0])
    expect(screen.queryByRole("dialog")).toBeNull()
  })

  it("supports native initialFocus/finalFocus values and forwards onOpenChange details", () => {
    const onOpenChange = vi.fn()
    function Controlled() {
      const [open, setOpen] = useState(true)
      return (
        <Dialog
          open={open}
          onOpenChange={(next, details) => {
            onOpenChange(next, details?.reason)
            setOpen(next)
          }}
        >
          <DialogContent initialFocus="none" finalFocus="none">
            <DialogTitle>Controlled</DialogTitle>
          </DialogContent>
        </Dialog>
      )
    }

    render(<Controlled />)
    expect(screen.getByRole("dialog")).toBeTruthy()

    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" })
    expect(onOpenChange).toHaveBeenCalledWith(false, "escape-key")
    expect(screen.queryByRole("dialog")).toBeNull()
  })
})

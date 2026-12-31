// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react"
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from "vitest"

import { Button } from "@/components/ui/button"
import { installGetAnimationsShim } from "@/test/animations"
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
} from "./alert-dialog"

let restoreGetAnimations: (() => void) | undefined

beforeAll(() => {
  restoreGetAnimations = installGetAnimationsShim()
})

afterAll(() => {
  restoreGetAnimations?.()
})

afterEach(cleanup)

describe("AlertDialog (@ui-sdk/react)", () => {
  it("opens via native function render without nested buttons and renders mobile bounds", () => {
    const onConfirm = vi.fn()
    render(
      <AlertDialog>
        <AlertDialogTrigger render={(props) => <Button {...(props as React.ComponentProps<typeof Button>)} variant="outline" />}>
          Delete item
        </AlertDialogTrigger>
        <AlertDialogContent size="sm" initialFocus="none" finalFocus="none">
          <AlertDialogHeader>
            <AlertDialogTitle>Delete item?</AlertDialogTitle>
            <AlertDialogDescription>This cannot be undone.</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction onClick={onConfirm}>Confirm</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    )

    const triggers = screen.getAllByRole("button", { name: "Delete item" })
    expect(triggers).toHaveLength(1)
    fireEvent.click(triggers[0])

    const dialog = screen.getByRole("alertdialog")
    expect(dialog.getAttribute("data-size")).toBe("sm")
    expect(dialog.getAttribute("data-open")).not.toBeNull()
    expect(dialog.className).toContain("max-w-[calc(100vw-2rem)]")
    expect(dialog.className).toContain("max-h-[90dvh]")
    expect(dialog.className).toContain("overflow-y-auto")

    fireEvent.click(screen.getByRole("button", { name: "Cancel" }))
    expect(onConfirm).not.toHaveBeenCalled()
    expect(screen.queryByRole("alertdialog")).toBeNull()
  })

  it("ignores outside backdrop clicks", () => {
    render(
      <AlertDialog defaultOpen>
        <AlertDialogContent>
          <AlertDialogTitle>Stay open</AlertDialogTitle>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    )

    const overlay = document.querySelector<HTMLElement>('[data-slot="alert-dialog-backdrop"]')
    expect(overlay).toBeTruthy()
    fireEvent.pointerDown(overlay!)
    fireEvent.click(overlay!)
    expect(screen.getByRole("alertdialog")).toBeTruthy()
  })
})

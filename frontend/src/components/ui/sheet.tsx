import * as React from "react"
import {
  Dialog as SheetPrimitive,
  DialogBackdrop as SheetBackdropPrimitive,
  DialogClose as SheetClosePrimitive,
  DialogContent as SheetContentPrimitive,
  DialogDescription as SheetDescriptionPrimitive,
  DialogTitle as SheetTitlePrimitive,
  DialogTrigger as SheetTriggerPrimitive,
} from "@ui-sdk/react/dialog"

import { cn } from "@/lib/utils"
import { Button } from "@/components/ui/button"
import { XIcon } from "lucide-react"

type RenderProp<TState> =
  | React.ReactElement<Record<string, unknown>>
  | ((props: Record<string, unknown>, state: TState) => React.ReactElement)

function adaptElementRender<TState>(
  render: RenderProp<TState> | undefined
): ((props: Record<string, unknown>, state: TState) => React.ReactElement) | undefined {
  if (!render) return undefined
  if (typeof render === "function") return render
  return (props) => {
    const elementProps = render.props as Record<string, unknown>
    const mergedClassName = cn(
      typeof props.className === "string" ? props.className : undefined,
      typeof elementProps.className === "string" ? elementProps.className : undefined
    )
    const composedClick =
      typeof props.onClick === "function" || typeof elementProps.onClick === "function"
        ? (event: React.MouseEvent<HTMLElement>) => {
            if (typeof elementProps.onClick === "function") {
              ;(elementProps.onClick as (e: React.MouseEvent<HTMLElement>) => void)(event)
            }
            if (!event.defaultPrevented && typeof props.onClick === "function") {
              ;(props.onClick as (e: React.MouseEvent<HTMLElement>) => void)(event)
            }
          }
        : undefined
    return React.cloneElement(render, {
      ...props,
      ...elementProps,
      className: mergedClassName || undefined,
      ...(composedClick ? { onClick: composedClick } : {}),
    })
  }
}

function Sheet({ ...props }: React.ComponentProps<typeof SheetPrimitive>) {
  return <SheetPrimitive data-slot="sheet" {...props} />
}

function SheetTrigger({
  render,
  ...props
}: Omit<React.ComponentProps<typeof SheetTriggerPrimitive>, "render"> & {
  render?: RenderProp<Parameters<NonNullable<Extract<React.ComponentProps<typeof SheetTriggerPrimitive>["render"], (...args: never[]) => unknown>>>[1]>
}) {
  return (
    <SheetTriggerPrimitive
      data-slot="sheet-trigger"
      render={adaptElementRender(render)}
      {...props}
    />
  )
}

function SheetClose({
  render,
  ...props
}: Omit<React.ComponentProps<typeof SheetClosePrimitive>, "render"> & {
  render?: RenderProp<Parameters<NonNullable<Extract<React.ComponentProps<typeof SheetClosePrimitive>["render"], (...args: never[]) => unknown>>>[1]>
}) {
  return (
    <SheetClosePrimitive
      data-slot="sheet-close"
      render={adaptElementRender(render)}
      {...props}
    />
  )
}

function SheetPortal({ children }: { children?: React.ReactNode }) {
  return <>{children}</>
}

function SheetOverlay({
  className,
  ...props
}: React.ComponentProps<typeof SheetBackdropPrimitive>) {
  return (
    <SheetBackdropPrimitive
      data-slot="sheet-overlay"
      className={cn(
        "fixed inset-0 z-50 bg-black/10 transition-opacity duration-150 data-closed:opacity-0 data-open:opacity-100 supports-backdrop-filter:backdrop-blur-xs",
        className
      )}
      {...props}
    />
  )
}

function SheetContent({
  className,
  children,
  side = "right",
  showCloseButton = true,
  ...props
}: Omit<React.ComponentProps<typeof SheetContentPrimitive>, "children"> & {
  children?: React.ReactNode
  side?: "top" | "right" | "bottom" | "left"
  showCloseButton?: boolean
}) {
  return (
    <SheetPortal>
      <SheetOverlay />
      <SheetContentPrimitive
        data-slot="sheet-content"
        data-side={side}
        className={cn(
          "fixed z-50 flex flex-col gap-4 bg-popover bg-clip-padding text-sm text-popover-foreground shadow-lg transition duration-200 ease-in-out outline-none data-closed:opacity-0 data-[side=bottom]:inset-x-0 data-[side=bottom]:bottom-0 data-[side=bottom]:h-auto data-[side=bottom]:border-t data-[side=bottom]:data-closed:translate-y-[2.5rem] data-[side=left]:inset-y-0 data-[side=left]:left-0 data-[side=left]:h-full data-[side=left]:w-3/4 data-[side=left]:border-r data-[side=left]:data-closed:translate-x-[-2.5rem] data-[side=right]:inset-y-0 data-[side=right]:right-0 data-[side=right]:h-full data-[side=right]:w-3/4 data-[side=right]:border-l data-[side=right]:data-closed:translate-x-[2.5rem] data-[side=top]:inset-x-0 data-[side=top]:top-0 data-[side=top]:h-auto data-[side=top]:border-b data-[side=top]:data-closed:translate-y-[-2.5rem] data-[side=left]:sm:max-w-sm data-[side=right]:sm:max-w-sm",
          className
        )}
        {...props}
      >
        {children}
        {showCloseButton && (
          <SheetClosePrimitive
            data-slot="sheet-close"
            render={(closeProps) => (
              <Button
                {...(closeProps as React.ComponentProps<typeof Button>)}
                variant="ghost"
                className={cn("absolute top-3 right-3", (closeProps as { className?: string }).className)}
                size="icon-sm"
              />
            )}
          >
            <XIcon />
            <span className="sr-only">Close</span>
          </SheetClosePrimitive>
        )}
      </SheetContentPrimitive>
    </SheetPortal>
  )
}

function SheetHeader({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="sheet-header"
      className={cn("flex flex-col gap-0.5 p-4", className)}
      {...props}
    />
  )
}

function SheetFooter({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="sheet-footer"
      className={cn("mt-auto flex flex-col gap-2 p-4", className)}
      {...props}
    />
  )
}

function SheetTitle({
  className,
  ...props
}: React.ComponentProps<typeof SheetTitlePrimitive>) {
  return (
    <SheetTitlePrimitive
      data-slot="sheet-title"
      className={cn(
        "font-heading text-base font-medium text-foreground",
        className
      )}
      {...props}
    />
  )
}

function SheetDescription({
  className,
  ...props
}: React.ComponentProps<typeof SheetDescriptionPrimitive>) {
  return (
    <SheetDescriptionPrimitive
      data-slot="sheet-description"
      className={cn("text-sm text-muted-foreground", className)}
      {...props}
    />
  )
}

export {
  Sheet,
  SheetTrigger,
  SheetClose,
  SheetContent,
  SheetHeader,
  SheetFooter,
  SheetTitle,
  SheetDescription,
}

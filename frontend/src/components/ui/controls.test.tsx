// @vitest-environment jsdom
import * as React from 'react';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest';

import { Avatar, AvatarFallback } from '@/components/ui/avatar';
import { Badge } from '@/components/ui/badge';
import { Breadcrumb, BreadcrumbItem, BreadcrumbLink, BreadcrumbList } from '@/components/ui/breadcrumb';
import { ButtonGroup, ButtonGroupText } from '@/components/ui/button-group';
import {
  Combobox,
  ComboboxChip,
  ComboboxChips,
  ComboboxChipsInput,
  ComboboxContent,
  ComboboxEmpty,
  ComboboxInput,
  ComboboxItem,
  ComboboxList,
  ComboboxValue,
} from '@/components/ui/combobox';
import {
  Command,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
  CommandSeparator,
  CommandShortcut,
} from '@/components/ui/command';
import { Item, ItemContent, ItemTitle } from '@/components/ui/item';
import { RadioGroup, RadioGroupItem } from '@/components/ui/radio-group';
import { ScrollArea } from '@/components/ui/scroll-area';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import {
  Sidebar,
  SidebarContent,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarProvider,
  SidebarTrigger,
} from '@/components/ui/sidebar';
import { Toggle } from '@/components/ui/toggle';
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group';
import { installGetAnimationsShim } from '@/test/animations';

let restoreGetAnimations: (() => void) | undefined;
let originalMatchMedia: PropertyDescriptor | undefined;
let originalInnerWidth: PropertyDescriptor | undefined;
let originalResizeObserver: typeof ResizeObserver | undefined;

beforeAll(() => {
  restoreGetAnimations = installGetAnimationsShim();

  originalInnerWidth = Object.getOwnPropertyDescriptor(window, 'innerWidth');
  Object.defineProperty(window, 'innerWidth', {
    configurable: true,
    writable: true,
    value: 390,
  });

  originalResizeObserver = globalThis.ResizeObserver;
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;

  originalMatchMedia = Object.getOwnPropertyDescriptor(window, 'matchMedia');
  Object.defineProperty(window, 'matchMedia', {
    configurable: true,
    writable: true,
    value: vi.fn().mockImplementation((query: string) => ({
      matches: query.includes('max-width'),
      media: query,
      onchange: null,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })),
  });
});

afterAll(async () => {
  await new Promise((resolve) => setTimeout(resolve, 0));

  restoreGetAnimations?.();

  if (originalInnerWidth) {
    Object.defineProperty(window, 'innerWidth', originalInnerWidth);
  }

  if (originalResizeObserver) {
    globalThis.ResizeObserver = originalResizeObserver;
  } else {
    delete (globalThis as { ResizeObserver?: unknown }).ResizeObserver;
  }

  if (originalMatchMedia) {
    Object.defineProperty(window, 'matchMedia', originalMatchMedia);
  } else {
    delete (window as { matchMedia?: unknown }).matchMedia;
  }
});

afterEach(cleanup);

describe('@ui-sdk/react migrated controls', () => {
  it('opens Select, renders options, and updates selected label', () => {
    const options = [
      { value: 'alpha', label: 'Alpha Model' },
      { value: 'beta', label: 'Beta Model' },
    ];
    function Harness() {
      const [value, setValue] = React.useState('alpha');
      return (
        <Select items={options} value={value} onValueChange={(next) => { if (next !== null) setValue(next); }}>
          <SelectTrigger aria-label="Model">
            <SelectValue />
          </SelectTrigger>
          <SelectContent align="start" alignItemWithTrigger={false}>
            {options.map((opt) => (
              <SelectItem key={opt.value} value={opt.value}>
                {opt.label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      );
    }

    render(<Harness />);
    const trigger = screen.getByRole('combobox', { name: 'Model' });
    expect(trigger.textContent).toContain('Alpha Model');

    fireEvent.click(trigger);
    const beta = screen.getByRole('option', { name: 'Beta Model' });
    fireEvent.click(beta);
    expect(trigger.textContent).toContain('Beta Model');
  });

  it('supports native Combobox filtering and selection', () => {
    const options = [
      { value: 'claude-sonnet', label: 'Claude Sonnet' },
      { value: 'gpt-5', label: 'GPT 5' },
    ];
    const onChange = vi.fn();

    function Harness() {
      const [selected, setSelected] = React.useState<string | null>('claude-sonnet');
      return (
        <Combobox
          items={options}
          value={selected}
          filter={(item, q) => `${item.value} ${item.label}`.toLowerCase().includes(q.trim().toLowerCase())}
          onValueChange={(next) => {
            setSelected(next);
            onChange(next ?? '');
          }}
        >
          <ComboboxInput aria-label="Search model" triggerLabel="Open models" />
          <ComboboxContent>
            <ComboboxEmpty>No matches</ComboboxEmpty>
            <ComboboxList>
              {(state) =>
                state.items.map((entry) => {
                  if (entry && typeof entry === 'object' && 'type' in entry) return null;
                  const item = typeof entry === 'string' ? { value: entry, label: entry } : { value: String(entry.value), label: entry.label };
                  return (
                    <ComboboxItem key={item.value} value={item.value}>
                      <span>{item.label}</span>
                    </ComboboxItem>
                  );
                })
              }
            </ComboboxList>
          </ComboboxContent>
        </Combobox>
      );
    }

    render(<Harness />);
    const openBtn = screen.getByRole('button', { name: 'Open models' });
    fireEvent.click(openBtn);
    const option = screen.getByRole('option', { name: 'GPT 5' });
    fireEvent.click(option);
    expect(onChange).toHaveBeenCalledWith('gpt-5');
  });

  it('supports multi-value Combobox chips with native query reason filtering', () => {
    const onChange = vi.fn();
    const reasons: string[] = [];

    function Harness() {
      const [anchor, setAnchor] = React.useState<HTMLDivElement | null>(null);
      const [tags, setTags] = React.useState<string[]>(['alpha']);
      const [query, setQuery] = React.useState('');
      const [open, setOpen] = React.useState(false);

      return (
        <Combobox
          multiple
          items={['beta', 'gamma']}
          filter={false}
          value={tags}
          open={open}
          onOpenChange={setOpen}
          query={query}
          onQueryChange={(text, details) => {
            reasons.push(details.reason);
            if (details.reason !== 'input-change') return;
            setQuery(text);
          }}
          onValueChange={(next) => {
            setTags(next);
            onChange(next);
          }}
        >
          <ComboboxChips ref={setAnchor}>
            <ComboboxValue>
              {(state) => {
                const chosen = Array.isArray(state.value) ? (state.value as string[]) : [];
                return (
                  <>
                    {chosen.map((tag) => (
                      <ComboboxChip key={tag} value={tag} aria-label={`#${tag}`}>
                        #{tag}
                      </ComboboxChip>
                    ))}
                    <ComboboxChipsInput
                      aria-label="Tags"
                      onKeyDown={(event) => {
                        if (event.key !== 'Enter') return;
                        event.preventDefault();
                        if (query.trim()) {
                          const next = [...tags, query.trim()];
                          setTags(next);
                          onChange(next);
                          setQuery('');
                        }
                      }}
                    />
                  </>
                );
              }}
            </ComboboxValue>
          </ComboboxChips>
          <ComboboxContent anchor={anchor}>
            <ComboboxList>
              {(state) =>
                state.items.map((entry) => {
                  if (entry && typeof entry === 'object' && 'type' in entry) return null;
                  const tag = typeof entry === 'string' ? entry : String(entry.value);
                  return (
                    <ComboboxItem key={tag} value={tag}>
                      #{tag}
                    </ComboboxItem>
                  );
                })
              }
            </ComboboxList>
          </ComboboxContent>
        </Combobox>
      );
    }

    render(<Harness />);
    expect(document.querySelector('[data-slot="combobox-chip"]')?.textContent).toContain('#alpha');
    const input = screen.getByRole('combobox', { name: 'Tags' });
    fireEvent.change(input, { target: { value: 'delta' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(onChange).toHaveBeenCalledWith(['alpha', 'delta']);
    expect(document.querySelectorAll('[data-slot="combobox-chip"]').length).toBe(2);
    expect(reasons).toContain('input-change');
  });

  it('filters Command items, renders group heading, and runs onSelect', async () => {
    const onSelect = vi.fn();
    render(
      <Command>
        <CommandInput aria-label="Search commands" placeholder="Search..." />
        <CommandList>
          <CommandGroup heading="Actions">
            <CommandItem value="open" onSelect={onSelect}>
              Open file
              <CommandShortcut>⌘O</CommandShortcut>
            </CommandItem>
            <CommandSeparator />
            <CommandItem value="close">Close tab</CommandItem>
          </CommandGroup>
        </CommandList>
        <CommandEmpty>Nothing found</CommandEmpty>
      </Command>,
    );

    expect(document.querySelector('[data-slot="command-group-label"]')?.textContent).toBe('Actions');
    const input = screen.getByRole('combobox', { name: 'Search commands' });
    fireEvent.change(input, { target: { value: 'open' } });
    const item = screen.getByRole('option', { name: 'Open file' });
    await waitFor(() => expect(item.hasAttribute('data-highlighted')).toBe(true));
    fireEvent.click(item);
    expect(onSelect).toHaveBeenCalledTimes(1);

    fireEvent.change(input, { target: { value: 'zzzzz' } });
    await waitFor(() =>
      expect(document.querySelector('[data-slot="command-empty"]')?.textContent).toContain('Nothing found'),
    );
  });

  it('handles RadioGroup, Toggle, and ToggleGroup state changes', () => {
    const onRadio = vi.fn();
    const onToggle = vi.fn();
    const onGroup = vi.fn();

    render(
      <div>
        <RadioGroup defaultValue="a" onValueChange={onRadio} aria-label="Mode">
          <RadioGroupItem value="a" aria-label="Option A" />
          <RadioGroupItem value="b" aria-label="Option B" />
        </RadioGroup>
        <Toggle aria-label="Favorite" defaultPressed={false} onPressedChange={onToggle}>
          Star
        </Toggle>
        <ToggleGroup
          spacing={0}
          value={['en']}
          onValueChange={onGroup}
          aria-label="Language"
        >
          <ToggleGroupItem value="en">EN</ToggleGroupItem>
          <ToggleGroupItem value="zh">ZH</ToggleGroupItem>
        </ToggleGroup>
      </div>,
    );

    fireEvent.click(screen.getByRole('radio', { name: 'Option B' }));
    expect(onRadio).toHaveBeenCalledWith('b', expect.anything());

    const toggle = screen.getByRole('button', { name: 'Favorite' });
    fireEvent.click(toggle);
    expect(toggle.getAttribute('aria-pressed')).toBe('true');
    expect(toggle.hasAttribute('data-pressed')).toBe(true);
    expect(onToggle).toHaveBeenCalledWith(true, expect.anything());

    const group = document.querySelector('[data-slot="toggle-group"]');
    expect(group?.getAttribute('data-orientation')).toBe('horizontal');
    fireEvent.click(screen.getByRole('button', { name: 'ZH' }));
    expect(onGroup).toHaveBeenCalledWith(['zh'], expect.anything());
  });

  it('renders Avatar, ScrollArea, and native function render layout primitives', () => {
    const onBadgeClick = vi.fn();
    const onItemClick = vi.fn();

    render(
      <div>
        <Avatar size="sm">
          <AvatarFallback>AB</AvatarFallback>
        </Avatar>
        <ScrollArea>
          <div>Scrollable content</div>
        </ScrollArea>
        <Badge
          variant="outline"
          render={(props) => <button {...(props as React.ComponentProps<'button'>)} type="button" onClick={onBadgeClick} />}
        >
          Tag
        </Badge>
        <Breadcrumb>
          <BreadcrumbList>
            <BreadcrumbItem>
              <BreadcrumbLink render={(props) => <a {...(props as React.ComponentProps<'a'>)} href="/home" />}>Home</BreadcrumbLink>
            </BreadcrumbItem>
          </BreadcrumbList>
        </Breadcrumb>
        <ButtonGroup>
          <ButtonGroupText render={(props) => <span {...(props as React.ComponentProps<'span'>)} />}>Label</ButtonGroupText>
        </ButtonGroup>
        <Item
          size="xs"
          render={(props) => <button {...(props as React.ComponentProps<'button'>)} type="button" onClick={onItemClick} />}
        >
          <ItemContent>
            <ItemTitle>File</ItemTitle>
          </ItemContent>
        </Item>
      </div>,
    );

    expect(document.querySelector('[data-slot="avatar-fallback"]')?.textContent).toBe('AB');
    expect(document.querySelector('[data-slot="scroll-area-scrollbar"]')?.getAttribute('data-orientation')).toBe('vertical');

    const badgeBtn = screen.getByRole('button', { name: 'Tag' });
    expect(badgeBtn.getAttribute('data-slot')).toBe('badge');
    expect(badgeBtn.getAttribute('data-variant')).toBe('outline');
    fireEvent.click(badgeBtn);
    expect(onBadgeClick).toHaveBeenCalledTimes(1);

    const crumb = screen.getByRole('link', { name: 'Home' });
    expect(crumb.getAttribute('data-slot')).toBe('breadcrumb-link');
    expect(document.querySelector('[data-slot="button-group-text"]')?.textContent).toBe('Label');

    const itemBtn = screen.getByRole('button', { name: 'File' });
    expect(itemBtn.getAttribute('data-slot')).toBe('item');
    expect(itemBtn.getAttribute('data-size')).toBe('xs');
    fireEvent.click(itemBtn);
    expect(onItemClick).toHaveBeenCalledTimes(1);
  });

  it('opens mobile Sidebar drawer via SidebarTrigger', () => {
    render(
      <SidebarProvider>
        <Sidebar>
          <SidebarContent>
            <SidebarMenu>
              <SidebarMenuItem>
                <SidebarMenuButton isActive>Dashboard</SidebarMenuButton>
              </SidebarMenuItem>
            </SidebarMenu>
          </SidebarContent>
        </Sidebar>
        <SidebarTrigger />
      </SidebarProvider>,
    );

    expect(document.querySelector('[data-mobile="true"]')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Toggle Sidebar' }));
    const mobileSheet = document.querySelector('[data-mobile="true"]');
    expect(mobileSheet).toBeTruthy();
    expect(mobileSheet?.textContent).toContain('Dashboard');
  });
});

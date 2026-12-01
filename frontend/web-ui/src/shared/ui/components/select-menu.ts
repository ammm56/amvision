export function selectMenuHost(trigger: HTMLElement | null): HTMLElement | 'body' {
  return trigger?.closest<HTMLElement>('[role="dialog"]') ?? 'body'
}

export function revealSelectOption(menu: HTMLElement | null, option: HTMLElement | null): void {
  if (!menu || !option) return
  const menuBounds = menu.getBoundingClientRect()
  const optionBounds = option.getBoundingClientRect()
  if (optionBounds.top < menuBounds.top) menu.scrollTop -= menuBounds.top - optionBounds.top
  else if (optionBounds.bottom > menuBounds.bottom) menu.scrollTop += optionBounds.bottom - menuBounds.bottom
}

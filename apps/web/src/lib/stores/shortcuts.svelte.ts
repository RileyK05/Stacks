/** The keyboard shortcuts sheet ("?" from anywhere outside a text box). */
class ShortcutsHelp {
  open = $state(false);

  show(): void {
    this.open = true;
  }

  hide(): void {
    this.open = false;
  }

  toggle(): void {
    this.open = !this.open;
  }
}

export const shortcutsHelp = new ShortcutsHelp();

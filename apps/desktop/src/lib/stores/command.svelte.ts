/** One command palette for the whole app (Ctrl K / Cmd K). */
class CommandPalette {
  open = $state(false);
  query = $state('');

  show(query = ''): void {
    this.query = query;
    this.open = true;
  }

  hide(): void {
    this.open = false;
    this.query = '';
  }

  toggle(query = ''): void {
    if (this.open) this.hide();
    else this.show(query);
  }
}

export const commandPalette = new CommandPalette();

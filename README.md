# School District Automation

A collection of automation tools for school district administrative operations. Built for macOS with Python 3 and zsh.

## Components

### Task Coordinator (`daily_coordinator.py`)

A task orchestration framework with:

- **Dependency graph**: Tasks declare dependencies, executed in topological order
- **Retry logic**: Configurable retries with exponential backoff
- **Health checks**: Pre-flight validation before task execution
- **Markdown logging**: Daily logs with task status, duration, and error details
- **Global watchdog**: SIGALRM-based timeout to catch hung processes

```bash
python daily_coordinator.py              # Run daily tasks
python daily_coordinator.py --all        # Daily + periodic tasks
python daily_coordinator.py --task NAME  # Run a specific task
python daily_coordinator.py --list       # List registered tasks
python daily_coordinator.py --dry-run    # Preview execution plan
```

### File Organizers

Shell scripts (zsh) for automated file sorting:

- **`organize_downloads.sh`** - Sorts ~/Downloads by file type (Documents, Images, Data, Archives, Code)
- **`organize_documents.sh`** - Sorts ~/Documents by file type (PDFs, Word, Spreadsheets, Presentations)
- **`organize_contracts.sh`** - Keyword-based categorization of legal documents (MOUs, contracts, software agreements)

Each script:
- Uses zsh glob qualifiers (`*(.N)`) for safe file matching
- Handles duplicate filenames with numeric suffixes
- Logs all moves to `~/Library/Logs/`
- Auto-trims logs to 1000 lines

### Integration

The coordinator can be triggered via:
- `launchd` plist for scheduled execution
- `.command` file for double-click launching
- Direct CLI invocation

## Requirements

- macOS (zsh required for shell scripts)
- Python 3.8+

## License

MIT

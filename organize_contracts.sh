#!/bin/zsh
#
# Contracts Folder Organizer
# Organizes loose files by document type (MOUs, Performance Contracts, Software, General)
#

TARGET_DIR="${CONTRACT_DIR:-$HOME/Documents/Contracts}"
LOG_FILE="$HOME/Library/Logs/organize_contracts.log"

# Create log directory if needed
mkdir -p "$(dirname "$LOG_FILE")"

log() {
    echo "$(date '+%Y-%m-%d %H:%M:%S') - $1" >> "$LOG_FILE"
}

log "Starting Contracts organization"

# Categories based on filename keywords
# Order matters — first match wins
get_category() {
    local filename_lower="${1:l}"

    case "$filename_lower" in
        *mou*|*memorandum*)
            echo "MOUs"
            ;;
        *performance*contract*|*performance*agreement*)
            echo "Performance_Contracts"
            ;;
        *software*|*sso*|*gasb*|*saas*|*sbita*)
            echo "Software_Contracts"
            ;;
        *contract*|*agreement*|*bid*|*proposal*)
            echo "General_Contracts"
            ;;
        *)
            echo "Other"
            ;;
    esac
}

move_file() {
    local file="$1"

    [[ ! -f "$file" ]] && return

    local filename="${file:t}"

    # Skip hidden files
    [[ "$filename" == .* ]] && return

    # Skip the Organize.command file
    [[ "$filename" == "Organize.command" ]] && return

    # Skip files being downloaded
    [[ "$filename" == *.crdownload ]] && return
    [[ "$filename" == *.part ]] && return
    [[ "$filename" == *.download ]] && return

    # Determine category from filename
    local category=$(get_category "$filename")
    local target_dir="$TARGET_DIR/$category"

    mkdir -p "$target_dir"

    local target_path="$target_dir/$filename"

    # Handle duplicates
    if [[ -e "$target_path" ]]; then
        local base="${filename:r}"
        local extension="${filename:e}"
        local counter=1
        while [[ -e "$target_dir/${base}_${counter}.${extension}" ]]; do
            ((counter++))
        done
        target_path="$target_dir/${base}_${counter}.${extension}"
    fi

    if mv "$file" "$target_path" 2>/dev/null; then
        log "Moved: $filename -> $category/"
        echo "  $filename -> $category/"
        ((moved_count++))
    else
        log "ERROR: Failed to move $filename"
        echo "  ERROR: Could not move $filename"
    fi
}

moved_count=0

echo ""
echo "=== Organizing Contracts ==="
echo ""

for file in "$TARGET_DIR"/*(.N); do
    move_file "$file"
done

if [[ $moved_count -eq 0 ]]; then
    echo "  No loose files to organize."
fi

echo ""
echo "=== Summary ==="
echo "Moved $moved_count file(s)."
echo "Log: $LOG_FILE"

log "Organization complete. Moved $moved_count files."

# Keep log trimmed to last 1000 lines
if [[ -f "$LOG_FILE" ]]; then
    tail -1000 "$LOG_FILE" > "$LOG_FILE.tmp" && mv "$LOG_FILE.tmp" "$LOG_FILE"
fi

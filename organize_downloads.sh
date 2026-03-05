#!/bin/zsh
#
# Downloads Folder Organizer
# Runs automatically via launchd to keep Downloads tidy
#

DOWNLOADS_DIR="$HOME/Downloads"
LOG_FILE="$HOME/Library/Logs/organize_downloads.log"

# Create log directory if needed
mkdir -p "$(dirname "$LOG_FILE")"

log() {
    echo "$(date '+%Y-%m-%d %H:%M:%S') - $1" >> "$LOG_FILE"
}

log "Starting Downloads organization"

# Create category folders
mkdir -p "$DOWNLOADS_DIR/Documents"
mkdir -p "$DOWNLOADS_DIR/Images"
mkdir -p "$DOWNLOADS_DIR/Data"
mkdir -p "$DOWNLOADS_DIR/Audio_Video"
mkdir -p "$DOWNLOADS_DIR/Archives"
mkdir -p "$DOWNLOADS_DIR/Code"
mkdir -p "$DOWNLOADS_DIR/Other"

# Function to get category based on extension
get_category() {
    local ext="$1"

    case "$ext" in
        pdf|docx|doc|xlsx|xls|pptx|ppt|txt|rtf|odt|ods|odp|pages|numbers|keynote)
            echo "Documents"
            ;;
        png|jpg|jpeg|heic|webp|gif|bmp|tiff|svg|ico)
            echo "Images"
            ;;
        csv|json|xml|sql|db|sqlite)
            echo "Data"
            ;;
        mp4|m4a|mp3|wav|mov|avi|mkv|m4v|flac|aac)
            echo "Audio_Video"
            ;;
        zip|gz|tar|rar|7z|dmg|pkg|iso)
            echo "Archives"
            ;;
        html|htm|jsx|js|ts|py|rb|sh|css|scss|java|c|cpp|h|php|md)
            echo "Code"
            ;;
        *)
            echo "Other"
            ;;
    esac
}

# Function to move a file to its category
move_file() {
    local file="$1"
    local source_dir="$2"

    [[ ! -f "$file" ]] && return

    local filename="${file:t}"

    # Skip hidden files
    [[ "$filename" == .* ]] && return

    # Skip files being downloaded
    [[ "$filename" == *.crdownload ]] && return
    [[ "$filename" == *.part ]] && return
    [[ "$filename" == *.download ]] && return

    # Skip the manual organizer command file
    [[ "$filename" == "Organize.command" ]] && return

    # Skip files modified in the last 5 minutes (might be in use) - only for main Downloads
    if [[ "$source_dir" == "$DOWNLOADS_DIR" ]]; then
        local file_mod=$(stat -f %m "$file")
        local now=$(date +%s)
        local file_age=$((now - file_mod))
        [[ $file_age -lt 300 ]] && return
    fi

    # Get file extension (lowercase)
    local extension="${filename:e}"
    extension="${extension:l}"

    # Skip files without extensions
    [[ -z "$extension" ]] && return

    # Find the right category
    local target_category=$(get_category "$extension")

    # Don't move if already in the right place
    [[ "$source_dir" == "$DOWNLOADS_DIR/$target_category" ]] && return

    # Determine target path
    local target_dir="$DOWNLOADS_DIR/$target_category"
    local target_path="$target_dir/$filename"

    # Handle duplicates - add number suffix if file exists
    if [[ -e "$target_path" ]]; then
        local base="${filename:r}"
        local counter=1
        while [[ -e "$target_dir/${base}_${counter}.${extension}" ]]; do
            ((counter++))
        done
        target_path="$target_dir/${base}_${counter}.${extension}"
    fi

    # Move the file
    if mv "$file" "$target_path" 2>/dev/null; then
        log "Moved: $filename -> $target_category/"
        ((moved_count++))
    else
        log "ERROR: Failed to move $filename"
    fi
}

# Count for summary
moved_count=0

# Process files in main Downloads directory
for file in "$DOWNLOADS_DIR"/*(.N); do
    move_file "$file" "$DOWNLOADS_DIR"
done

# Also process files in Other/ that might need re-sorting (from previous buggy run)
if [[ -d "$DOWNLOADS_DIR/Other" ]]; then
    for file in "$DOWNLOADS_DIR/Other"/*(.N); do
        move_file "$file" "$DOWNLOADS_DIR/Other"
    done
fi

log "Organization complete. Moved $moved_count files."

# Keep log file from growing too large (keep last 1000 lines)
if [[ -f "$LOG_FILE" ]]; then
    tail -1000 "$LOG_FILE" > "$LOG_FILE.tmp" && mv "$LOG_FILE.tmp" "$LOG_FILE"
fi

echo "Done! Moved $moved_count files. Check ~/Library/Logs/organize_downloads.log for details."

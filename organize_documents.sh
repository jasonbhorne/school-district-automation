#!/bin/zsh
#
# Documents Folder Organizer
# Sorts loose files in ~/Documents into category subfolders
#

DOCUMENTS_DIR="$HOME/Documents"
LOG_FILE="$HOME/Library/Logs/organize_documents.log"

# Create log directory if needed
mkdir -p "$(dirname "$LOG_FILE")"

log() {
    echo "$(date '+%Y-%m-%d %H:%M:%S') - $1" >> "$LOG_FILE"
}

log "Starting Documents organization"

# Create category folders
mkdir -p "$DOCUMENTS_DIR/PDFs"
mkdir -p "$DOCUMENTS_DIR/Word_Docs"
mkdir -p "$DOCUMENTS_DIR/Spreadsheets"
mkdir -p "$DOCUMENTS_DIR/Presentations"
mkdir -p "$DOCUMENTS_DIR/Images"
mkdir -p "$DOCUMENTS_DIR/Videos"
mkdir -p "$DOCUMENTS_DIR/Code_Notebooks"
mkdir -p "$DOCUMENTS_DIR/Data"
mkdir -p "$DOCUMENTS_DIR/Web"
mkdir -p "$DOCUMENTS_DIR/Other"

# Function to get category based on extension
get_category() {
    local ext="$1"

    case "$ext" in
        pdf)
            echo "PDFs"
            ;;
        docx|doc|rtf|odt|pages|txt)
            echo "Word_Docs"
            ;;
        xlsx|xls|ods|numbers|csv)
            echo "Spreadsheets"
            ;;
        pptx|ppt|keynote|odp)
            echo "Presentations"
            ;;
        png|jpg|jpeg|heic|webp|gif|bmp|tiff|svg|ico)
            echo "Images"
            ;;
        mp4|m4a|mp3|wav|mov|avi|mkv|m4v|flac|aac)
            echo "Videos"
            ;;
        py|ipynb|r|rmd|swift|sh|command|js|ts|java|c|cpp|h)
            echo "Code_Notebooks"
            ;;
        json|xml|sql|db|sqlite|sas7bdat)
            echo "Data"
            ;;
        html|htm|css|scss)
            echo "Web"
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

    # Skip the manual organizer command file
    [[ "$filename" == "Organize.command" ]] && return

    # Get file extension (lowercase)
    local extension="${filename:e}"
    extension="${extension:l}"

    # Skip files without extensions
    [[ -z "$extension" ]] && return

    # Find the right category
    local target_category=$(get_category "$extension")

    # Don't move if already in the right place
    [[ "$source_dir" == "$DOCUMENTS_DIR/$target_category" ]] && return

    # Determine target path
    local target_dir="$DOCUMENTS_DIR/$target_category"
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

# Process loose files in main Documents directory only
for file in "$DOCUMENTS_DIR"/*(.N); do
    move_file "$file" "$DOCUMENTS_DIR"
done

log "Organization complete. Moved $moved_count files."

# Keep log file from growing too large (keep last 1000 lines)
if [[ -f "$LOG_FILE" ]]; then
    tail -1000 "$LOG_FILE" > "$LOG_FILE.tmp" && mv "$LOG_FILE.tmp" "$LOG_FILE"
fi

echo "Done! Moved $moved_count files. Check ~/Library/Logs/organize_documents.log for details."

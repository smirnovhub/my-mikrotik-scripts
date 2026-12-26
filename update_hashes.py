import re
import json
import sys
import zlib
import argparse
import hashlib
import subprocess

from pathlib import Path
from typing import Callable, Dict, List, Set

KEY_CONFIG = "config"
KEY_BASE_URL = "base_url"
KEY_HASH_ALGORITHM = "hash_algorithm"
KEY_HASH_LIST_FILE = "hash_list_file"
KEY_HASH_LIST_FILES_PATH = "hash_list_files_path"
KEY_HASH_LIST_FILES_PATTERN = "hash_list_files_pattern"
KEY_HASH_LIST_EXCLUDE = "hash_list_exclude"
KEY_HASH_LIST_FILES = "hash_list_files"
KEY_HASH_LIST_RECURSIVE = "hash_list_recursive"
KEY_SETUP_FILE = "setup_file"
KEY_EXAMPLE_URL = "example_url"
KEY_EXAMPLE_METHOD = "example_method"

# Regular expression to find startup scripts array
STARTUP_SCRIPTS_PATTERN = re.compile(r"(:local\s+startupScripts\s*\{)(.*?)(\})", re.DOTALL)

HASH_FUNCTIONS: Dict[str, Callable[[Path], str]] = {
  "crc32": lambda filepath: f"{zlib.crc32(filepath.read_bytes()):08x}",
  "md5": lambda filepath: hashlib.md5(filepath.read_bytes()).hexdigest(),
  "sha1": lambda filepath: hashlib.sha1(filepath.read_bytes()).hexdigest(),
  "sha256": lambda filepath: hashlib.sha256(filepath.read_bytes()).hexdigest(),
  "sha512": lambda filepath: hashlib.sha512(filepath.read_bytes()).hexdigest(),
}

def process_task(task: dict) -> bool:
  if not all(k in task for k in (KEY_HASH_ALGORITHM, KEY_HASH_LIST_FILE, KEY_BASE_URL)):
    print(f"Error: missing required keys in task: {task}")
    return False

  # Ensure at least 'path' or 'files' is provided in the configuration
  if KEY_HASH_LIST_FILES_PATH not in task and KEY_HASH_LIST_FILES not in task:
    print(f"Error: task must contain either '{KEY_HASH_LIST_FILES_PATH}' or '{KEY_HASH_LIST_FILES}': {task}")
    return False

  raw_algorithm = task.get(KEY_HASH_ALGORITHM)
  if not isinstance(raw_algorithm, str):
    print(f"Error: unsupported hash algorithm '{raw_algorithm}'")
    return False

  algorithm = raw_algorithm.lower()
  if algorithm not in HASH_FUNCTIONS:
    print(f"Error: unsupported hash algorithm '{raw_algorithm}'")
    return False

  hash_list_file_raw = task.get(KEY_HASH_LIST_FILE)
  if not isinstance(hash_list_file_raw, str) or not hash_list_file_raw:
    print(f"Error: invalid '{KEY_HASH_LIST_FILE}' in task: {task}")
    return False

  base_url = task.get(KEY_BASE_URL)
  if base_url is None:
    print(f"Error: missing '{KEY_BASE_URL}' in task: {task}")
    return False

  repo_root = Path.cwd()
  hash_list_path = repo_root / hash_list_file_raw
  target_files: List[Path] = []

  # Collect explicitly defined files or scan the directory based on configuration
  if KEY_HASH_LIST_FILES in task:
    files = task[KEY_HASH_LIST_FILES]

    if not isinstance(files, list):
      print(f"Error: '{KEY_HASH_LIST_FILES}' must be a list: {task}")
      return False

    if not files:
      print(f"Error: '{KEY_HASH_LIST_FILES}' is empty: {task}")
      return False

    for f_name in files:
      if not isinstance(f_name, str):
        print(f"Error: invalid file entry in '{KEY_HASH_LIST_FILES}': {f_name!r}")
        return False

      file_path = repo_root / f_name
      if not file_path.exists() or not file_path.is_file() or file_path.stat().st_size == 0:
        print(f"Error: file missing or empty: {f_name}")
        return False
      target_files.append(file_path)

    if not target_files:
      print(f"Error: no valid files found in the explicit list for task: {task}")
      return False
  else:
    search_path_raw = task.get(KEY_HASH_LIST_FILES_PATH)
    if not isinstance(search_path_raw, str) or not search_path_raw:
      print(f"Error: search path missing or not a directory: {search_path_raw}")
      return False

    target_path = repo_root / search_path_raw
    if not target_path.exists() or not target_path.is_dir():
      print(f"Error: search path missing or not a directory: {search_path_raw}")
      return False

    pattern = task.get(KEY_HASH_LIST_FILES_PATTERN, "")
    if not pattern:
      print(f"Error: file pattern should be specified: {task}")
      return False

    is_recursive = task.get(KEY_HASH_LIST_RECURSIVE, False)

    if not isinstance(is_recursive, bool):
      print(f"Error: '{KEY_HASH_LIST_RECURSIVE}' must be a bool, "
            f"got {type(is_recursive).__name__}")
      return False

    files = target_path.rglob(pattern) if is_recursive else target_path.glob(pattern)

    target_files.extend(files)

    if not target_files:
      print(f"Error: no files found for pattern '{pattern}' in path '{search_path_raw}'.")
      return False

  seen_names: Dict[str, Path] = {}
  duplicate_paths: Set[Path] = set()

  # Track files by their base name to catch duplicates across different directories
  for f_path in target_files:
    file_name = f_path.name
    if file_name in seen_names:
      duplicate_paths.add(f_path)
      # Add the original file that claimed this name to clarify the conflict
      duplicate_paths.add(seen_names[file_name])
    else:
      seen_names[file_name] = f_path

  # Trigger error and halt if duplicate names exist
  if duplicate_paths:
    formatted_dupes = "\n".join(p.as_posix() for p in duplicate_paths)
    print(f"Error: duplicate file names detected across paths:\n{formatted_dupes}")
    return False

  lines_to_keep: List[str] = []

  # Extract existing comments from the list file before truncation
  if not hash_list_path.exists():
    print(f"Error: list file {hash_list_file_raw} not found.")
    return False

  with open(hash_list_path, "r", encoding = "utf-8") as f:
    all_lines = f.readlines()

  example_line_index = -1
  last_comment_index = -1

  for i, line in enumerate(all_lines):
    if line.lstrip().startswith("#"):
      last_comment_index = i
      if line.strip().endswith("Example:"):
        example_line_index = i

  method = task.get(KEY_EXAMPLE_METHOD)
  example_url = task.get(KEY_EXAMPLE_URL)
  if method and example_line_index != -1:
    lines_to_keep = all_lines[:example_line_index + 1]
    if lines_to_keep and not lines_to_keep[-1].endswith("\n"):
      lines_to_keep[-1] += "\n"

    list_rel_path = Path(hash_list_file_raw).as_posix()
    example_prefix = example_url if example_url is not None else ""
    full_list_url = f"{example_prefix}{list_rel_path}"

    lines_to_keep.append(f"# :global {method}\n")
    lines_to_keep.append(f"# ${method} {full_list_url}\n")
  elif last_comment_index != -1:
    lines_to_keep = all_lines[:last_comment_index + 1]
    if lines_to_keep and not lines_to_keep[-1].endswith("\n"):
      lines_to_keep[-1] += "\n"

  # Ensure clean separation between comments and the newly generated payload
  lines_to_keep.append("\n")

  setup_file_raw = task.get(KEY_SETUP_FILE)
  setup_file = setup_file_raw.strip() if isinstance(setup_file_raw, str) else ""
  if setup_file:
    script_file_path = repo_root / setup_file
    if not update_startup_script(
        repo_root = repo_root,
        script_file_path = script_file_path,
        rsc_files = target_files,
    ):
      print(f"Error: failed to update startup script {setup_file}")
      return False

  # Filter out excluded files by checking substring presence
  if KEY_HASH_LIST_EXCLUDE in task:
    exclude_list = task[KEY_HASH_LIST_EXCLUDE]

    if not isinstance(exclude_list, list):
      print(f"Error: '{KEY_HASH_LIST_EXCLUDE}' must be a list: {task}")
      return False

    if not exclude_list:
      print(f"Error: '{KEY_HASH_LIST_EXCLUDE}' is empty: {task}")
      return False

    target_files = [
      f_path for f_path in target_files if not any(ex_str in f_path.as_posix() for ex_str in exclude_list)
    ]

  # Append fresh hash data for every localized file directly to the output buffer
  for f_path in sorted(target_files):
    hash_value = HASH_FUNCTIONS[algorithm](f_path)

    file_url = f"{base_url}{f_path.relative_to(repo_root).as_posix()}"

    last_commit_hash = get_last_commit_hash(f_path)
    file_url = file_url.replace("!COMMIT_HASH!", last_commit_hash)

    lines_to_keep.append(f"{hash_value} {file_url}\n")

  with open(
      hash_list_path,
      "w",
      encoding = "utf-8",
      newline = "\n",
  ) as f:
    f.writelines(lines_to_keep)

  print(f"Successfully updated {hash_list_file_raw} with {len(target_files)} files.")
  return True

def get_last_commit_hash(file_path: Path) -> str:
  result = subprocess.run(
    [
      "git",
      "-C",
      str(file_path.parent),
      "log",
      "-1",
      "--format=%H",
      "--",
      file_path.name,
    ],
    check = True,
    capture_output = True,
    text = True,
  )
  return result.stdout.strip()

def update_startup_script(
  repo_root: Path,
  script_file_path: Path,
  rsc_files: List[Path],
) -> bool:
  script_file_relative_path = script_file_path.relative_to(repo_root).as_posix()

  # Check if target file exists
  if not script_file_path.exists() or not script_file_path.is_file():
    print(f"Error: file not found at {script_file_relative_path}")
    return False

  # Exclude the startup script itself
  filtered_rsc_files = [script for script in sorted(rsc_files) if script != script_file_path]

  # Format the new list content
  formatted_scripts = ";\n".join(f'    "{script.stem}"' for script in filtered_rsc_files)

  new_block_content = f"\n{formatted_scripts}\n"

  # Read target file content
  with open(script_file_path, "r", encoding = "utf-8") as f:
    content = f.read()

  # Search for the variable using regex
  match = STARTUP_SCRIPTS_PATTERN.search(content)
  if not match:
    print(f"Error: ':local startupScripts' variable not found in {script_file_relative_path}")
    return False

  # Replace the old content inside the block with the new list
  updated_content = STARTUP_SCRIPTS_PATTERN.sub(
    lambda match: f"{match.group(1)}{new_block_content}{match.group(3)}",
    content,
  )

  # Write back to the target file
  with open(script_file_path, "w", encoding = "utf-8", newline = "\n") as f:
    f.write(updated_content)

  print(f"Successfully updated startupScripts in {script_file_relative_path} with {len(filtered_rsc_files)} files.")
  return True

def process_config(config_path: Path) -> bool:
  if not config_path.exists():
    print(f"Error: configuration file {config_path} not found.")
    return False

  try:
    with open(config_path, "r", encoding = "utf-8") as f:
      data = json.load(f)
  except Exception as e:
    print(f"Error parsing JSON configuration file {config_path}: {e}")
    return False

  if not isinstance(data, dict) or KEY_CONFIG not in data or KEY_BASE_URL not in data:
    print(f"Error: JSON configuration must be an object containing '{KEY_BASE_URL}' and a '{KEY_CONFIG}' list.")
    return False

  base_url = data.get(KEY_BASE_URL)
  example_method = data.get(KEY_EXAMPLE_METHOD)
  example_url = data.get(KEY_EXAMPLE_URL)
  tasks = data.get(KEY_CONFIG)

  if not isinstance(tasks, list):
    print(f"Error: '{KEY_CONFIG}' must be a list of objects.")
    return False

  for entry in tasks:
    if not isinstance(entry, dict):
      print(f"Error: invalid entry in configuration: {entry}")
      return False

    # Inject base_url and method into the task dictionary
    entry[KEY_BASE_URL] = base_url
    entry[KEY_EXAMPLE_URL] = example_url
    entry[KEY_EXAMPLE_METHOD] = example_method

    if not process_task(entry):
      return False

  return True

if __name__ == "__main__":
  parser = argparse.ArgumentParser(
    description = "Update file checksums based on JSON config.",
    formatter_class = lambda prog: argparse.HelpFormatter(
      prog,
      max_help_position = 50,
      width = 100,
    ),
  )

  parser.add_argument(
    "-c",
    "--config",
    required = True,
    type = Path,
    help = "Path to JSON configuration file containing update targets",
  )

  args = parser.parse_args()

  if not process_config(args.config):
    sys.exit(1)

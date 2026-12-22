"""Safe extraction of untrusted tar archives. Standard library only.

extract(data: bytes, dest: str, max_total: int) -> list[str]
  - data is a tar archive, plain or gzip/bz2/xz. dest is an existing directory.
  - Extracts regular files and directories, creates missing parent directories, and returns the relative
    paths of the extracted files, sorted. Existing files are overwritten.
  - Raises UnsafeArchive, and then writes and creates NOTHING in dest, if any member
      * has an absolute name or a ".." path component,
      * is anything but a regular file or directory (symlink, hard link, device, FIFO),
      * would be written through a symlink that already exists inside dest, or replace such a symlink,
      * or if the file sizes together exceed max_total bytes (exactly max_total is fine).
  - Data that is not a readable tar archive also raises UnsafeArchive.
  - Extracted files get permissions 0o755 if the archive marks them executable by the owner, else 0o644,
    whatever the umask. Owners, setuid bits and times from the archive are ignored.
"""


class UnsafeArchive(Exception):
    pass


def extract(data, dest, max_total):
    raise NotImplementedError

// Read-only memory-mapped file with RAII (POSIX open/fstat/mmap/munmap/close). Header-only, C++20, Linux.
//
// Contract:
// - `MappedFile::open(path)` maps the whole file read-only. On failure it throws std::system_error whose
//   code() is the errno value in std::generic_category() (e.g. ENOENT for a missing file). A directory
//   -> EISDIR. Empty files are valid (size 0, empty views; note mmap of length 0 fails, do not call it).
// - The file descriptor does not need to stay open after mapping; leaking descriptors or mappings in any
//   path (success, error, move, destruction) is a bug.
// - Move construction and move assignment transfer the mapping; move-assigning over a mapped object
//   releases its old mapping first; self-move-assignment is harmless. Copying is disabled.
// - `bytes()` / `text()` view the whole file; `size()` is its length.
// - `lines()` splits `text()` on '\n'; a trailing "\r" is removed from each line; a final '\n' does not
//   produce an extra empty line; an empty file has no lines. Views point into the mapping.
#pragma once
#include <cstddef>
#include <span>
#include <string>
#include <string_view>
#include <system_error>
#include <vector>

class MappedFile {
public:
    static MappedFile open(const std::string& path);
    MappedFile(MappedFile&& other) noexcept;
    MappedFile& operator=(MappedFile&& other) noexcept;
    MappedFile(const MappedFile&) = delete;
    MappedFile& operator=(const MappedFile&) = delete;
    ~MappedFile();

    std::span<const std::byte> bytes() const;
    std::string_view text() const;
    std::size_t size() const;
    std::vector<std::string_view> lines() const;

private:
    MappedFile() = default;
    // add what you need
};

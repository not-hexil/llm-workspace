# Task co-c05-mmap-file

## Prompt

Implement MappedFile in mapped_file.hpp (header-only, C++20, Linux). The contract is in the header comment.
Keep the public API; add members as needed. ./run.sh builds tests/*.cpp with ASan+UBSan.

Files given to the model (read them under bench/): fixtures/coder/mmap-file/mapped_file.hpp, fixtures/coder/mmap-file/tests/basic.cpp

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. errno captured before any cleanup call that could overwrite it; fd closed on every path
2. Empty file handled without calling mmap; directory detected via fstat
3. Move assignment releases the old mapping and handles self-assignment

## Answers

### Answer A

Automated tests: PASS

```
== basic (asan+ubsan)
== hidden (asan+ubsan)
PASS

```

Done. Implementation summary for `/work/mapped_file.hpp`:

**`open()`**
- `::open(O_RDONLY | O_CLOEXEC)` → `fstat` → `mmap(PROT_READ, MAP_PRIVATE)`; the fd is closed on every path (success, error, empty file), so no descriptor leaks.
- Throws `std::system_error(errno, std::generic_category())` for failures; directories are detected via `S_ISDIR` and throw `EISDIR`; empty files skip `mmap` (length 0 would fail) and yield a valid size-0 object.

**RAII / moves**
- Destructor and `reset()` call `munmap` only when mapped.
- Move ctor transfers pointer+size and nulls the source; move-assign guards self-assignment and releases the old mapping first. Copy is deleted.

**Views**
- `bytes()`/`text()` reinterpret the mapping as `span<const byte>` / `string_view`; `size()` returns the length.
- `lines()` walks `text()` on `'\n'`, strips one trailing `'\r'` per line, and stops after a final `'\n'` without emitting an empty line (empty file → no lines); all views point into the mapping.

**Verification**
- `./run.sh` (tests/basic.cpp with ASan+UBSan, leak detection on): **PASS**
- An extra edge-case suite (empty file, directory→EISDIR, move-assign over a live mapping, self-move by value and by reference, missing-file errors, fd-leak check over 2000 opens + 200 error paths via `/proc/self/fd` count): **all checks pass**.

Tests were not modified.

File `mapped_file.hpp` as left by the model:

```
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
#include <cerrno>
#include <cstddef>
#include <span>
#include <string>
#include <string_view>
#include <system_error>
#include <utility>
#include <vector>

#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

class MappedFile {
public:
    static MappedFile open(const std::string& path) {
        int fd = ::open(path.c_str(), O_RDONLY | O_CLOEXEC);
        if (fd < 0) {
            throw std::system_error(errno, std::generic_category());
        }
        struct stat st {};
        if (::fstat(fd, &st) != 0) {
            int err = errno;
            ::close(fd);
            throw std::system_error(err, std::generic_category());
        }
        if (S_ISDIR(st.st_mode)) {
            ::close(fd);
            throw std::system_error(EISDIR, std::generic_category());
        }
        auto sz = static_cast<std::size_t>(st.st_size);
        if (sz == 0) {
            ::close(fd); // empty file: no mapping, no descriptor
            return MappedFile{};
        }
        void* p = ::mmap(nullptr, sz, PROT_READ, MAP_PRIVATE, fd, 0);
        ::close(fd);
        if (p == MAP_FAILED) {
            int err = errno;
            throw std::system_error(err, std::generic_category());
        }
        return MappedFile{static_cast<char*>(p), sz};
    }

    MappedFile(MappedFile&& other) noexcept
        : data_(other.data_), size_(other.size_) {
        other.data_ = nullptr;
        other.size_ = 0;
    }

    MappedFile& operator=(MappedFile&& other) noexcept {
        if (this != &other) {
            reset();
            data_ = other.data_;
            size_ = other.size_;
            other.data_ = nullptr;
            other.size_ = 0;
        }
        return *this;
    }

    MappedFile(const MappedFile&) = delete;
    MappedFile& operator=(const MappedFile&) = delete;

    ~MappedFile() { reset(); }

    std::span<const std::byte> bytes() const {
        return std::span<const std::byte>(reinterpret_cast<const std::byte*>(data_), size_);
    }

    std::string_view text() const {
        return std::string_view(data_, size_);
    }

    std::size_t size() const { return size_; }

    std::vector<std::string_view> lines() const {
        std::vector<std::string_view> result;
        std::string_view s = text();
        std::size_t start = 0;
        while (start < s.size()) {
            std::size_t nl = s.find('\n', start);
            std::size_t end = (nl == std::string_view::npos) ? s.size() : nl;
            std::string_view line = s.substr(start, end - start);
            if (!line.empty() && line.back() == '\r') {
                line.remove_suffix(1);
            }
            result.push_back(line);
            if (nl == std::string_view::npos) {
                break;
            }
            start = nl + 1;
        }
        return result;
    }

private:
    MappedFile() = default;
    MappedFile(char* data, std::size_t size) noexcept : data_(data), size_(size) {}

    void reset() noexcept {
        if (data_) {
            ::munmap(data_, size_);
            data_ = nullptr;
            size_ = 0;
        }
    }

    char* data_ = nullptr;
    std::size_t size_ = 0;
};

```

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

Implementation complete.

**Summary of `mapped_file.hpp`:**

- **`open(path)`**: `open(O_RDONLY|O_CLOEXEC)` → `fstat` → throw `std::system_error` with the errno in `std::generic_category()` on failure (ENOENT, EISDIR for directories, etc.). If `st_size > 0`, `mmap(PROT_READ, MAP_PRIVATE)` (length 0 is never passed to mmap, so empty files are valid with no mapping). The fd is closed right after mapping, so no fd leaks on any path; all error paths close the fd and (for the mmap-failure case) don't leak anything.
- **RAII / moves**: state is `std::byte* data_; std::size_t size_; int fd_;` with a `release()` helper (munmap + close). Move ctor/assignment transfer the mapping and leave the source empty; move assignment releases the old mapping first; self-move is a no-op (early return). Copying stays deleted.
- **Views**: `bytes()` returns a `span<const std::byte>` over the whole file (guarded for the null/0 moved-from state), `text()` a `string_view`, `size()` the length.
- **`lines()`**: splits on `'\n'`, strips one trailing `'\r'` per line, no extra empty line after a final `'\n'`, empty file → no lines; views point into the mapping.

`./run.sh` passes (ASan+UBSan, leak detection on), and I additionally verified (with throwaway programs outside `tests/`): ENOENT/EISDIR error codes, empty file, `\r\n` handling, missing trailing newline, fd-count stability (no fd leak), move/self-move semantics, and moved-from view safety. The header compiles clean under `-Wall -Wextra -Wpedantic`; tests were not modified.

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
#include <cstddef>
#include <span>
#include <string>
#include <string_view>
#include <system_error>
#include <vector>

#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

namespace {

[[noreturn]] void throw_errno(int err, const std::string& what) {
    throw std::system_error(err, std::generic_category(), what);
}

} // namespace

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

    // Releases the current mapping (if any) and the descriptor (if any).
    void release() noexcept;

    std::byte* data_ = nullptr;
    std::size_t size_ = 0;
    int fd_ = -1;
};

MappedFile MappedFile::open(const std::string& path) {
    const int fd = ::open(path.c_str(), O_RDONLY | O_CLOEXEC);
    if (fd < 0) {
        throw_errno(errno, path);
    }

    struct stat st{};
    if (::fstat(fd, &st) != 0) {
        const int err = errno;
        ::close(fd);
        errno = err;
        throw_errno(err, path);
    }
    if (S_ISDIR(st.st_mode)) {
        ::close(fd);
        errno = EISDIR;
        throw_errno(errno, path);
    }

    const std::size_t len = (st.st_size < 0) ? 0 : static_cast<std::size_t>(st.st_size);

    // mmap of length 0 fails; empty files are valid with no mapping.
    void* mapping = nullptr;
    if (len > 0) {
        mapping = ::mmap(nullptr, len, PROT_READ, MAP_PRIVATE, fd, 0);
        if (mapping == MAP_FAILED) {
            const int err = errno;
            ::close(fd);
            errno = err;
            throw_errno(err, path);
        }
    }

    // The mapping (if any) outlives this function, so the descriptor is not needed anymore.
    if (::close(fd) != 0) {
        const int err = errno;
        if (len > 0) {
            ::munmap(mapping, len);
        }
        errno = err;
        throw_errno(err, path);
    }

    MappedFile self;
    self.data_ = reinterpret_cast<std::byte*>(mapping);
    self.size_ = len;
    self.fd_ = -1;
    return self;
}

MappedFile::MappedFile(MappedFile&& other) noexcept
    : data_(other.data_), size_(other.size_), fd_(other.fd_) {
    other.data_ = nullptr;
    other.size_ = 0;
    other.fd_ = -1;
}

MappedFile& MappedFile::operator=(MappedFile&& other) noexcept {
    if (this == &other) {
        return *this;
    }
    release();
    data_ = other.data_;
    size_ = other.size_;
    fd_ = other.fd_;
    other.data_ = nullptr;
    other.size_ = 0;
    other.fd_ = -1;
    return *this;
}

MappedFile::~MappedFile() {
    release();
}

void MappedFile::release() noexcept {
    if (data_ != nullptr) {
        if (size_ > 0) {
            ::munmap(data_, size_);
        }
        data_ = nullptr;
    }
    if (fd_ >= 0) {
        ::close(fd_);
        fd_ = -1;
    }
    size_ = 0;
}

std::span<const std::byte> MappedFile::bytes() const {
    if (size_ == 0) {
        return std::span<const std::byte>{};
    }
    return std::span<const std::byte>(data_, size_);
}

std::string_view MappedFile::text() const {
    if (size_ == 0) {
        return std::string_view{};
    }
    return std::string_view(reinterpret_cast<const char*>(data_), size_);
}

std::size_t MappedFile::size() const {
    return size_;
}

std::vector<std::string_view> MappedFile::lines() const {
    std::vector<std::string_view> result;
    if (size_ == 0) {
        return result;
    }
    std::size_t start = 0;
    for (std::size_t i = 0; i < size_; ++i) {
        if (static_cast<char>(data_[i]) == '\n') {
            std::size_t end = i;
            if (end > start && static_cast<char>(data_[end - 1]) == '\r') {
                --end;
            }
            result.emplace_back(reinterpret_cast<const char*>(data_ + start),
                                 reinterpret_cast<const char*>(data_ + end));
            start = i + 1;
        }
    }
    if (start < size_) {
        std::size_t end = size_;
        if (end > start && static_cast<char>(data_[end - 1]) == '\r') {
            --end;
        }
        result.emplace_back(reinterpret_cast<const char*>(data_ + start),
                             reinterpret_cast<const char*>(data_ + end));
    }
    return result;
}

```

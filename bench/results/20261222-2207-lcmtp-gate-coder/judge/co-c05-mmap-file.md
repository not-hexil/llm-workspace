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

All done. `./run.sh` passes (ASan+UBSan clean, no leaks detected).

## Summary

Implemented `MappedFile` in `mapped_file.hpp` (header-only, C++20, Linux), keeping the public API exactly as specified:

**`open(path)`**
- `::open(path, O_RDONLY)`, then `::fstat` to get the size and detect directories (throws `std::system_error` with the errno value in `std::generic_category()`).
- Maps the whole file `PROT_READ`/`MAP_PRIVATE`; skips `mmap` for empty files (length 0 would fail) so they're valid with size 0 and empty views.
- Every failure path closes the fd before throwing — no descriptor or mapping leaks.

**RAII / moves**
- Private `release()` unmaps and closes; called by destructor, move-assignment (before taking over the new mapping), and move-construction sources.
- Move constructor and move assignment transfer ownership and leave the source empty (`size() == 0`); self-move-assignment is guarded and harmless. Copying is deleted.

**Views**
- `bytes()`/`text()` return spans/views over the mapping (empty views for a null/empty mapping); `size()` returns the length.
- `lines()` splits `text()` on `'\n'`, strips a trailing `'\r'` from each line, doesn't emit an extra empty line for a final `'\n'`, and returns nothing for an empty file. All returned views point into the mapping.

Verified beyond the provided test with a scratch test covering empty files, directories (EISDIR), self-move, move-assignment over a mapped object, files without trailing newlines, and view-into-mapping invariants — all clean under ASan+UBSan. No test files were modified.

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
#include <vector>

#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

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

    // Unmaps the current mapping (if any) and closes the descriptor (if any).
    void release() noexcept;

    void* data_ = nullptr;   // mmap'd region, nullptr when empty/unmapped
    std::size_t size_ = 0;   // mapped length in bytes
    int fd_ = -1;            // retained descriptor (not required for access, kept for cleanliness)
};

inline MappedFile MappedFile::open(const std::string& path) {
    int fd = ::open(path.c_str(), O_RDONLY);
    if (fd < 0) {
        throw std::system_error(errno, std::generic_category(), "open");
    }

    struct stat st {};
    if (::fstat(fd, &st) != 0) {
        int e = errno;
        ::close(fd);
        throw std::system_error(e, std::generic_category(), "fstat");
    }
    if (S_ISDIR(st.st_mode)) {
        ::close(fd);
        throw std::system_error(EISDIR, std::generic_category(), "read a directory");
    }

    MappedFile mf;
    mf.fd_ = fd;
    if (st.st_size > 0) {
        // mmap of length 0 fails, so skip it for empty files (valid, zero-length view).
        void* p = ::mmap(nullptr, static_cast<std::size_t>(st.st_size), PROT_READ,
                         MAP_PRIVATE, fd, 0);
        if (p == MAP_FAILED) {
            int e = errno;
            ::close(fd);
            mf.fd_ = -1;
            throw std::system_error(e, std::generic_category(), "mmap");
        }
        mf.data_ = p;
        mf.size_ = static_cast<std::size_t>(st.st_size);
    }
    return mf;
}

inline MappedFile::MappedFile(MappedFile&& other) noexcept
    : data_(other.data_), size_(other.size_), fd_(other.fd_) {
    other.data_ = nullptr;
    other.size_ = 0;
    other.fd_ = -1;
}

inline MappedFile& MappedFile::operator=(MappedFile&& other) noexcept {
    if (this != &other) {
        release();
        data_ = other.data_;
        size_ = other.size_;
        fd_ = other.fd_;
        other.data_ = nullptr;
        other.size_ = 0;
        other.fd_ = -1;
    }
    return *this;
}

inline MappedFile::~MappedFile() {
    release();
}

inline void MappedFile::release() noexcept {
    if (data_ != nullptr) {
        ::munmap(data_, size_);
        data_ = nullptr;
        size_ = 0;
    }
    if (fd_ >= 0) {
        ::close(fd_);
        fd_ = -1;
    }
}

inline std::span<const std::byte> MappedFile::bytes() const {
    if (data_ == nullptr) return {};
    return std::span<const std::byte>(static_cast<const std::byte*>(data_), size_);
}

inline std::string_view MappedFile::text() const {
    if (data_ == nullptr) return {};
    return std::string_view(static_cast<const char*>(data_), size_);
}

inline std::size_t MappedFile::size() const {
    return size_;
}

inline std::vector<std::string_view> MappedFile::lines() const {
    std::vector<std::string_view> out;
    std::string_view t = text();
    std::size_t pos = 0;
    while (pos < t.size()) {
        std::size_t nl = t.find('\n', pos);
        std::string_view line;
        if (nl == std::string_view::npos) {
            line = t.substr(pos);
            pos = t.size();
        } else {
            line = t.substr(pos, nl - pos);
            pos = nl + 1;
        }
        if (!line.empty() && line.back() == '\r') {
            line.remove_suffix(1);
        }
        out.push_back(line);
    }
    return out;
}
```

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

Done. Implemented `MappedFile` in `/work/mapped_file.hpp` (header-only, C++20, Linux).

**Summary:**
- **`open()`**: `open(O_RDONLY|O_CLOEXEC)` with `EINTR` retry, `fstat` for size, directory check → throws `EISDIR`; throws `std::system_error(errno, std::generic_category())` on any failure. Skips `mmap` for empty files (avoids the length-0 `EINVAL`). Closes the fd on every path — success, `fstat` error, directory, and `mmap` failure.
- **Move semantics**: move ctor/assign transfer the pointer and null the source; move-assign releases the old mapping first; self-move-assignment is guarded; copy deleted; destructor `munmap`s.
- **Views**: `bytes()`/`text()`/`size()` are zero-cost spans over the mapping; `lines()` splits on `\n`, strips a trailing `\r` per line, doesn't emit a trailing empty line, and returns no lines for an empty file. All views point into the mapping.

**Verified:** `./run.sh` passes (`basic` under ASan+UBSan), plus a scratch test (not in `tests/`) covering empty files, `EISDIR`, `ENOENT`, CRLF/no-trailing-newline/multi-newline splitting, move-over/self-move, and an fd-leak check (200 opens → fd count unchanged). No test files were modified.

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
#include <fcntl.h>
#include <span>
#include <string>
#include <string_view>
#include <sys/mman.h>
#include <sys/stat.h>
#include <system_error>
#include <unistd.h>
#include <vector>

class MappedFile {
public:
    static MappedFile open(const std::string& path) {
        int fd = ::open(path.c_str(), O_RDONLY | O_CLOEXEC);
        if (fd < 0) {
            const int err = errno;
            if (err == EINTR) { // retry once on signal
                fd = ::open(path.c_str(), O_RDONLY | O_CLOEXEC);
                if (fd < 0) throw_sys_err(errno);
            } else {
                throw_sys_err(err);
            }
        }

        struct stat st {};
        if (::fstat(fd, &st) != 0) {
            const int err = errno;
            ::close(fd);
            throw_sys_err(err);
        }

        MappedFile m;
        if (S_ISDIR(st.st_mode)) {
            ::close(fd);
            throw_sys_err(EISDIR);
        }

        if (st.st_size > 0) {
            void* p = ::mmap(nullptr, static_cast<std::size_t>(st.st_size), PROT_READ, MAP_PRIVATE, fd, 0);
            if (p == MAP_FAILED) {
                const int err = errno;
                ::close(fd);
                throw_sys_err(err);
            }
            m.data_ = p;
            m.size_ = static_cast<std::size_t>(st.st_size);
        }
        // The descriptor is no longer needed once the mapping is in place (or if size is 0).
        ::close(fd);
        return m;
    }

    MappedFile(MappedFile&& other) noexcept
        : data_(other.data_), size_(other.size_) {
        other.data_ = nullptr;
        other.size_ = 0;
    }

    MappedFile& operator=(MappedFile&& other) noexcept {
        if (this != &other) {
            release();
            data_ = other.data_;
            size_ = other.size_;
            other.data_ = nullptr;
            other.size_ = 0;
        }
        return *this;
    }

    MappedFile(const MappedFile&) = delete;
    MappedFile& operator=(const MappedFile&) = delete;

    ~MappedFile() { release(); }

    std::span<const std::byte> bytes() const {
        return std::span<const std::byte>(reinterpret_cast<const std::byte*>(data_), size_);
    }

    std::string_view text() const { return std::string_view(static_cast<const char*>(data_), size_); }

    std::size_t size() const { return size_; }

    std::vector<std::string_view> lines() const {
        std::vector<std::string_view> out;
        const std::string_view sv = text();
        std::size_t pos = 0;
        while (pos < sv.size()) {
            const std::size_t nl = sv.find('\n', pos);
            std::string_view line;
            if (nl == std::string_view::npos) {
                line = sv.substr(pos);
                pos = sv.size();
            } else {
                line = sv.substr(pos, nl - pos);
                pos = nl + 1;
            }
            if (!line.empty() && line.back() == '\r') line.remove_suffix(1);
            out.push_back(line);
        }
        return out;
    }

private:
    MappedFile() = default;

    void release() noexcept {
        if (data_ != nullptr) {
            ::munmap(data_, size_);
            data_ = nullptr;
            size_ = 0;
        }
    }

    [[noreturn]] static void throw_sys_err(int err) {
        throw std::system_error(std::error_code(err, std::generic_category()));
    }

    void* data_ = nullptr;
    std::size_t size_ = 0;
};
```

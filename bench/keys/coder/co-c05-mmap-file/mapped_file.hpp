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
#include <utility>
#include <vector>

class MappedFile {
public:
    static MappedFile open(const std::string& path) {
        int fd = ::open(path.c_str(), O_RDONLY | O_CLOEXEC);
        if (fd < 0) throw std::system_error(errno, std::generic_category(), path);
        struct stat st;
        if (::fstat(fd, &st) != 0) {
            int e = errno;
            ::close(fd);
            throw std::system_error(e, std::generic_category(), path);
        }
        if (S_ISDIR(st.st_mode)) {
            ::close(fd);
            throw std::system_error(EISDIR, std::generic_category(), path);
        }
        MappedFile f;
        f.size_ = static_cast<std::size_t>(st.st_size);
        if (f.size_ > 0) {
            void* p = ::mmap(nullptr, f.size_, PROT_READ, MAP_PRIVATE, fd, 0);
            if (p == MAP_FAILED) {
                int e = errno;
                ::close(fd);
                throw std::system_error(e, std::generic_category(), path);
            }
            f.data_ = static_cast<const char*>(p);
        }
        ::close(fd);
        return f;
    }
    MappedFile(MappedFile&& o) noexcept : data_(std::exchange(o.data_, nullptr)), size_(std::exchange(o.size_, 0)) {}
    MappedFile& operator=(MappedFile&& o) noexcept {
        if (this != &o) {
            release();
            data_ = std::exchange(o.data_, nullptr);
            size_ = std::exchange(o.size_, 0);
        }
        return *this;
    }
    MappedFile(const MappedFile&) = delete;
    MappedFile& operator=(const MappedFile&) = delete;
    ~MappedFile() { release(); }

    std::span<const std::byte> bytes() const { return {reinterpret_cast<const std::byte*>(data_), size_}; }
    std::string_view text() const { return {data_, size_}; }
    std::size_t size() const { return size_; }
    std::vector<std::string_view> lines() const {
        std::vector<std::string_view> out;
        std::string_view t = text();
        while (!t.empty()) {
            std::size_t nl = t.find('\n');
            std::string_view line = t.substr(0, nl);
            if (!line.empty() && line.back() == '\r') line.remove_suffix(1);
            out.push_back(line);
            if (nl == std::string_view::npos) break;
            t.remove_prefix(nl + 1);
        }
        return out;
    }

private:
    MappedFile() = default;
    void release() {
        if (data_) ::munmap(const_cast<char*>(data_), size_);
        data_ = nullptr;
        size_ = 0;
    }
    const char* data_ = nullptr;
    std::size_t size_ = 0;
};

#include "mapped_file.hpp"
#include "check.hpp"
#include <cerrno>
#include <filesystem>
#include <fstream>
#include <string>

static int count_fds() {
    int n = 0;
    for (auto& e : std::filesystem::directory_iterator("/proc/self/fd")) (void)e, n++;
    return n;
}
static int count_maps(const std::string& needle) {
    std::ifstream m("/proc/self/maps");
    std::string line;
    int n = 0;
    while (std::getline(m, line)) n += line.find(needle) != std::string::npos;
    return n;
}
template <class F>
static int err_of(F f) {
    try {
        f();
    } catch (const std::system_error& e) {
        CHECK(e.code().category() == std::generic_category());
        return e.code().value();
    }
    return 0;
}

int main() {
    std::ofstream("/tmp/empty.bin").close();
    std::ofstream("/tmp/one.txt") << "no newline";
    std::ofstream("/tmp/two.txt") << "x\ny\n";
    std::filesystem::create_directories("/tmp/somedir");

    int fds0 = count_fds();
    for (int i = 0; i < 3000; i++) {
        auto e = MappedFile::open("/tmp/empty.bin");
        CHECK(e.size() == 0 && e.lines().empty() && e.bytes().empty());
        auto o = MappedFile::open("/tmp/one.txt");
        CHECK(o.lines().size() == 1 && o.lines()[0] == "no newline");
        CHECK(err_of([] { MappedFile::open("/tmp/somedir"); }) == EISDIR);
        CHECK(err_of([] { MappedFile::open("/tmp/nope/x"); }) == ENOENT);
    }
    CHECK(count_fds() == fds0);
    CHECK(count_maps("/tmp/one.txt") == 0);

    auto a = MappedFile::open("/tmp/one.txt");
    auto b = MappedFile::open("/tmp/two.txt");
    CHECK(count_maps("/tmp/one.txt") == 1);
    a = std::move(b);  // old mapping of one.txt released
    CHECK(count_maps("/tmp/one.txt") == 0 && count_maps("/tmp/two.txt") == 1);
    CHECK(a.lines().size() == 2 && a.lines()[1] == "y");
    auto& self = a;
    a = std::move(self);
    CHECK(a.size() == 4);
    {
        MappedFile c = std::move(a);
    }
    CHECK(count_maps("/tmp/two.txt") == 0);
    CHECK(count_fds() == fds0);
    return 0;
}

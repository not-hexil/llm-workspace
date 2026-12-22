#include "mapped_file.hpp"
#include "check.hpp"
#include <cerrno>
#include <fstream>
#include <string>

static void write(const std::string& p, const std::string& s) {
    std::ofstream(p, std::ios::binary) << s;
}

int main() {
    write("/tmp/a.txt", "alpha\r\nbeta\n\ngamma\n");
    auto f = MappedFile::open("/tmp/a.txt");
    CHECK(f.size() == 19 && f.text().substr(0, 5) == "alpha");
    auto ls = f.lines();
    CHECK(ls.size() == 4 && ls[0] == "alpha" && ls[1] == "beta" && ls[2].empty() && ls[3] == "gamma");
    bool threw = false;
    try {
        MappedFile::open("/tmp/does-not-exist");
    } catch (const std::system_error& e) {
        threw = e.code() == std::error_code(ENOENT, std::generic_category());
    }
    CHECK(threw);
    MappedFile g = std::move(f);
    CHECK(g.size() == 19 && f.size() == 0);
    return 0;
}

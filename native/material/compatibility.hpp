#pragma once
#include <elf.h>
#include <fstream>
#include <string>
#include <vector>

namespace material {
// Inspect the running ELF, rather than a potentially upgraded executable on
// PATH. Exact compiler identity is a rejection guard, not an ABI guarantee.
inline bool compilerMatches(const char* path, const std::string& compiler) {
    std::ifstream file(path, std::ios::binary);
    Elf64_Ehdr header{};
    if (!file.read(reinterpret_cast<char*>(&header), sizeof(header)) ||
        std::string(reinterpret_cast<char*>(header.e_ident), 4) != std::string("\177ELF", 4) ||
        header.e_ident[EI_CLASS] != ELFCLASS64 || header.e_ident[EI_DATA] != ELFDATA2LSB ||
        header.e_shentsize != sizeof(Elf64_Shdr) || !header.e_shnum || header.e_shstrndx >= header.e_shnum)
        return false;
    std::vector<Elf64_Shdr> sections(header.e_shnum);
    file.seekg(header.e_shoff);
    if (!file.read(reinterpret_cast<char*>(sections.data()), sections.size() * sizeof(Elf64_Shdr))) return false;
    auto strings = sections[header.e_shstrndx];
    if (strings.sh_size > 1024 * 1024) return false;
    std::string names(strings.sh_size, '\0');
    file.seekg(strings.sh_offset); if (!file.read(names.data(), names.size())) return false;
    for (auto& section : sections) {
        if (section.sh_name >= names.size() || names.find('\0', section.sh_name) == std::string::npos) continue;
        if (std::string(names.c_str() + section.sh_name) != ".comment" || section.sh_size > 65536) continue;
        std::string text(section.sh_size, '\0');
        file.seekg(section.sh_offset); if (!file.read(text.data(), text.size())) return false;
        auto identity = std::string("GCC: (GNU) ") + compiler + '\0';
        return text.find(identity) != std::string::npos;
    }
    return false;
}
}

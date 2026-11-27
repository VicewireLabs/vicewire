// Private offline display of a public devnet balance. F6 toggles the panel.
#include <shvi/vi_ui.hpp>
#include <atomic>
#include <chrono>
#include <charconv>
#include <ctime>
#include <cstdlib>
#include <fstream>
#include <string>
#include <vector>

namespace {
std::atomic<bool> visible{true};
std::atomic<bool> pressed{false};
std::atomic<bool> order_view{false};
std::atomic<bool> order_key_down{false};

bool address(const std::string& value) {
    return value.size() >= 32 && value.size() <= 44 &&
        value.find_first_not_of("123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz") == std::string::npos;
}

bool number(const std::string& value, std::uint64_t& out) {
    const auto parsed = std::from_chars(value.data(), value.data()+value.size(),out);
    return !value.empty() && parsed.ptr == value.data()+value.size() && parsed.ec == std::errc();
}

std::string sol(std::uint64_t amount) {
    std::string whole = std::to_string(amount/1000000000);
    std::string fraction = std::to_string(1000000000 + amount%1000000000).substr(1);
    while (!fraction.empty() && fraction.back() == '0') fraction.pop_back();
    return whole + (fraction.empty() ? "" : "." + fraction) + " SOL";
}

void on_key(uint32_t vk, int down, void*) {
    if (vk == 0x75 && pressed.exchange(down != 0) != (down != 0) && down)
        visible.store(!visible.load());
    if (vk == 0x76 && order_key_down.exchange(down != 0) != (down != 0) && down)
        order_view.store(!order_view.load());
}

std::vector<std::string> purchase(const char* file, const std::string& payer) {
    std::ifstream input(file);
    std::vector<std::string> fields;
    std::string value;
    while (fields.size() <= 13 && std::getline(input, value)) {
        if (!value.empty() && value.back() == '\r') value.pop_back();
        if (value.size() > 64 || value.find_first_of("\r\n") != std::string::npos) return {"Purchase unavailable"};
        fields.push_back(value);
    }
    std::uint64_t amount=0, fee=0, network=0, slot=0, expires=0;
    if (fields.size()!=13 || fields[0]!="1" || fields[1]!="EtWTRABZaYq6iMfeYKouRu166VU2xqa1wcaWoxPkrZBG" ||
        !address(payer) || fields[2]!=payer || fields[3].size()!=32 || fields[3].find_first_not_of("0123456789abcdef")!=std::string::npos ||
        fields[4].empty() || fields[4].size()>35 || fields[4].find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 ._-")!=std::string::npos ||
        !address(fields[5]) || !address(fields[6]) || !number(fields[7],amount) || !number(fields[8],fee) || !number(fields[9],network) ||
        !number(fields[11],slot) || !number(fields[12],expires) || expires==0)
        return {"Purchase unavailable"};
    const auto& state = fields[10];
    std::string status;
    if (state=="credited" && slot>0) status="Paid / finalized slot "+std::to_string(slot);
    else if (state=="awaiting wallet") status=expires<=static_cast<std::uint64_t>(std::time(nullptr)) ? "Quote expired / refresh to check" : "Awaiting wallet approval";
    else if (state=="pending") status="Awaiting finality";
    else if (state=="failed" && slot>0) status="Payment failed / finalized slot "+std::to_string(slot);
    else if (state=="manual review") status="Payment under review";
    else if (state=="expired awaiting reconciliation") status="Quote expired / no receipt yet";
    else if (state=="settlement unavailable") status="Settlement check unavailable";
    else return {"Purchase unavailable"};
    return {"Item  "+fields[4],"Status  "+status,"Merchant  "+sol(amount),fields[5],"Service fee  "+sol(fee),fields[6],"Network fee  "+sol(network)};
}

void run(void*) {
    const char* path = std::getenv("BUCKME_WALLET_SNAPSHOT");
    if (!path || !*path) return;
    shvi::vi::EngineBackend draw;
    auto next_read = std::chrono::steady_clock::now();
    std::vector<std::string> lines;
    std::uint64_t captured = 0;
    bool cached = false;
    bool logged = false;
    const char* order_path = std::getenv("BUCKME_ORDER_SNAPSHOT");
    std::vector<std::string> order_lines;
    std::string watched;
    for (;;) {
        if (visible.load()) {
            auto now = std::chrono::steady_clock::now();
            if (now >= next_read) {
                std::ifstream input(path);
                if (input) {
                    std::vector<std::string> fields;
                    std::string line;
                    while (fields.size() < 8 && std::getline(input,line)) {
                        if (!line.empty() && line.back() == '\r') line.pop_back();
                        if (line.size() > 64) break;
                        fields.push_back(line);
                    }
                    std::uint64_t amount = 0, slot = 0, read_time = 0;
                    const bool valid = fields.size() == 7 && fields[0] == "1" &&
                        fields[1] == "EtWTRABZaYq6iMfeYKouRu166VU2xqa1wcaWoxPkrZBG" &&
                        fields[2].size() >= 32 && fields[2].size() <= 44 &&
                        fields[2].find_first_not_of("123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz") == std::string::npos &&
                        number(fields[3],amount) && number(fields[4],slot) && number(fields[5],read_time) &&
                        read_time > 0 && read_time <= static_cast<std::uint64_t>(std::time(nullptr)) &&
                        (fields[6] == "fresh" || fields[6] == "cached");
                    if (valid) {
                        watched = fields[2];
                        captured = read_time;
                        cached = fields[6] == "cached";
                        lines = {fields[2], sol(amount), "Finalized slot " + std::to_string(slot)};
                        const auto stamp = static_cast<std::time_t>(read_time);
                        std::tm utc{};
                        char formatted[34]{};
                        if (gmtime_s(&utc, &stamp) == 0 && std::strftime(formatted,sizeof(formatted),"Read %Y-%m-%d %H:%M:%S UTC",&utc))
                            lines.push_back(formatted);
                    } else {
                        watched.clear();
                        captured = 0;
                        lines = {"Balance unavailable"};
                    }
                }
                if (lines.empty()) lines.push_back("Balance unavailable");
                if (order_path) order_lines = purchase(order_path, watched);
                next_read = now + std::chrono::seconds(1);
            }
            shvi::ui::DrawCmd box{};
            box.kind = shvi::ui::DrawCmd::Rect;
            box.x = .025f; box.y = .07f; box.w = .46f; box.h = .205f;
            const bool show_order = order_path && order_view.load();
            if (show_order) box.h = .31f;
            box.color = {17, 19, 23, 245};
            draw.Draw(box);
            shvi::ui::DrawCmd label{};
            label.kind = shvi::ui::DrawCmd::Text;
            label.align = shvi::ui::Align::Left;
            label.x = .040f; label.y = .084f; label.scale = .45f;
            label.color = {127, 236, 191, 255};
            const auto age = static_cast<std::int64_t>(std::time(nullptr)) - static_cast<std::int64_t>(captured);
            label.text = "Vicewire wallet  /  Solana Devnet";
            if (show_order) label.text = "Vicewire purchase  /  Devnet  /  F7 wallet";
            else if (order_path) label.text += "  /  F7 purchase";
            if (!show_order && captured > 0 && (cached || age >= 60))
                label.text += "  /  Cached " + std::to_string(age < 0 ? 0 : age) + "s ago";
            draw.Draw(label);
            label.scale = .35f;
            label.color = {244, 245, 247, 255};
            for (const auto& row : show_order ? order_lines : lines) {
                label.y += .035f;
                label.text = row;
                draw.Draw(label);
            }
            if (!logged) {
                shvi::api()->log("solana_watch: submitted first devnet panel draw");
                logged = true;
            }
        }
        shvi::wait(0);
    }
}
}

extern "C" SHVI_PLUGIN_EXPORT int shvi_plugin_load(const shvi_api* api) {
    if (!shvi_api_compatible(api)) return SHVI_E_ABI_MISMATCH;
    shvi::api() = api;
    int rc = api->keyboard_register(on_key, nullptr);
    if (rc != SHVI_OK) return rc;
    return api->script_register(SHVI_THIS_MODULE, run, nullptr);
}

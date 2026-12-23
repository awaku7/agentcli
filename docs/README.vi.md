<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>
<h1 align="center">UAG</h1>
<p align="center"><strong>Universal AI Gateway</strong><br>Mô hình AI của bạn. Công cụ của bạn. Môi trường của bạn.</p>

<p align="center">
  <a href="https://github.com/awaku7/agentcli/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/awaku7/agentcli/ci.yml?style=flat-square&label=CI" alt="CI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/v/uag?style=flat-square" alt="PyPI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/pyversions/uag?style=flat-square" alt="Python versions"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/github/license/awaku7/agentcli?style=flat-square" alt="License"></a>
  <a href="https://pepy.tech/projects/uag"><img src="https://static.pepy.tech/personalized-badge/uag?period=total&units=INTERNATIONAL_SYSTEM&left_color=grey&right_color=green&left_text=downloads" alt="Downloads"></a>
</p>

<p align="center">
  <a href="#bắt-đầu-nhanh">Bắt đầu nhanh</a> ·
  <a href="#giao-diện">Giao diện</a> ·
  <a href="#an-toàn-và-dữ-liệu-của-bạn">An toàn</a> ·
  <a href="#uag-làm-được-gì">Tính năng</a> ·
  <a href="#tài-liệu">Tài liệu</a> ·
  <a href="../README.md">English</a> ·
  <a href="README.translations.md">Ngôn ngữ khác</a>
</p>

---

**UAG là tác nhân AI mã nguồn mở chạy trên máy của chính bạn.** Bạn chọn mô hình ngôn ngữ; UAG cung cấp cho nó công cụ để làm việc với tệp, mã nguồn, trình duyệt, dịch vụ đã kết nối và thiết bị. Bạn có thể đổi mô hình mà không phải đổi công cụ hay cách làm việc.

- **Mô hình tùy chọn.** Hơn 30 nhà cung cấp, từ OpenAI, Claude và Gemini đến các mô hình cục bộ qua Ollama, llama.cpp hoặc LM Studio.
- **Công cụ thực tế.** Hơn 200 công cụ có sẵn, cùng với máy chủ MCP, Agent Skills và plugin.
- **Một tác nhân, nhiều giao diện.** Terminal, ứng dụng máy tính, trình duyệt hoặc một tác nhân khác.

UAG không kèm theo mô hình. Bạn cần khóa API của một nhà cung cấp đám mây, hoặc một mô hình chạy cục bộ.

## Bắt đầu nhanh
<!-- README-SYNC:quick-start -->

Bạn cần **Python 3.11 trở lên**. Cài UAG từ [PyPI](https://pypi.org/project/uag/) rồi khởi động trong thư mục bạn muốn làm việc:

```bash
python -m pip install --upgrade uag
uag
```

Nếu chưa cấu hình nhà cung cấp, `uag` sẽ mở trình hướng dẫn thiết lập. Để tự mở phần thiết lập:

| Lệnh | Mở ra |
| :--- | :--- |
| `uag setup` | Cửa sổ thiết lập. Theo mặc định, cài đặt được lưu vào tệp mã hóa `.env.sec`. |
| `uag setup --cli` | Trình hướng dẫn trong terminal mà `uag` mở ở lần chạy đầu. Nếu bạn không chọn mã hóa, khóa API được lưu dạng văn bản thuần trong `.env`. |

Sau đó hãy yêu cầu một việc:

```text
> Kho Git này có gì thay đổi? Tóm tắt các rủi ro.
> Tìm hướng dẫn di chuyển của thư viện này và liệt kê các bước ảnh hưởng đến chúng ta.
> Đọc các tệp trong thư mục này và viết báo cáo dài một trang.
```

Gõ `:help` để xem lệnh và `:exit` để thoát. Nhấn **F12** để dừng câu trả lời.

**Các gói được cài khi dùng lần đầu.** Gói cơ bản khá nhỏ, nên UAG chạy `pip` để thêm gói tùy chọn khi một tính năng cần đến. Đặt `UAGENT_AUTO_INSTALL=prompt` để được hỏi trước, hoặc `off` để chặn việc này. Để cài sẵn các nhóm chính:

```bash
python -m pip install "uag[core,providers,tools]"
```

Với Windows, [hướng dẫn cài đặt](QUICKSTART.md) trình bày từng bước, kể cả môi trường ảo.

## Giao diện
<!-- README-SYNC:interfaces -->

Tất cả đều dùng chung một tác nhân và cùng bộ công cụ.

| Giao diện | Khởi động | Ghi chú |
| :--- | :--- | :--- |
| **CLI** | `uag` | Làm việc trong terminal, script và tự động hóa |
| **Máy tính** | `uagg` | Cửa sổ riêng |
| **Web** | `uagw` | Trò chuyện và phòng trong trình duyệt, mặc định chỉ dùng trên máy này |
| **Máy chủ A2A** | `uaga` | Cho phép tác nhân khác gọi UAG; cần `UAGENT_A2A_TOKEN` |
| **VS Code** | [Hướng dẫn tiện ích](VSCODE.md) (tiếng Nhật) | Được dựng từ kho mã này |

Hãy cấu hình nhà cung cấp trước khi khởi động giao diện khác ngoài CLI. Giao diện máy tính và Web cần thêm gói:

```bash
# Máy tính
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

Xem [tùy chọn khởi động](USAGE.vi.md) và [phím tắt](KEYBOARD.md).

## An toàn và dữ liệu của bạn
<!-- README-SYNC:safety -->

UAG có thể thay đổi tệp, chạy lệnh và gọi dịch vụ bên ngoài. Hãy nắm các thiết lập mặc định sau trước khi giao việc:

- **Công cụ chạy với quyền của bạn.** CLI, ứng dụng máy tính, giao diện Web trên máy này và máy chủ A2A **mặc định không chạy trong sandbox**.
- **Dữ liệu được gửi đến mô hình bạn chọn.** Yêu cầu của bạn, cùng nội dung tệp và kết quả công cụ mà tác nhân đọc, được gửi đến nhà cung cấp đó. Với mô hình cục bộ, dữ liệu ở lại trên máy bạn, trừ khi công cụ gọi dịch vụ bên ngoài.
- **Thao tác nhạy cảm có thể hỏi trước.** Công cụ dùng `human_ask` để xin xác nhận. Auto-pilot bỏ qua các câu hỏi này, trừ khi bạn đặt công cụ ở chế độ [luôn xác nhận](auto-pilot-absconfirm.md) (tiếng Nhật).
- **Thông tin đăng nhập có thể được mã hóa**, trong `.env.sec` hoặc trình quản lý thông tin đăng nhập của hệ điều hành.
- **OpenTelemetry đang tắt** cho đến khi bạn bật.

Khi mở giao diện Web ra mạng, sandbox MXC sẽ được bật; nếu sandbox không khả dụng, công cụ sẽ không chạy. Máy chủ A2A mặc định lắng nghe trên mọi giao diện mạng và chỉ dùng sandbox khi bạn chọn. Trước khi mở một trong hai, hãy đọc:

- [Thiết lập sandbox mặc định cho Web từ xa và A2A](REMOTE_MXC_DEFAULT.md)
- [Hỗ trợ sandbox theo nền tảng](SANDBOX_MXC.md)
- [Đăng nhập Web và phòng](WEB_IDENTITY_MEMORY.md)
- [Chính sách cho tổ chức](ENTERPRISE_POLICY.md)

## UAG làm được gì
<!-- README-SYNC:capabilities -->

| Lĩnh vực | Ví dụ |
| :--- | :--- |
| **Mã nguồn** | Tìm trong kho mã, xem lịch sử Git, sửa tệp, chạy linter và kiểm thử |
| **Tài liệu và đa phương tiện** | Đọc và ghi tệp Office và PDF, phân tích và tạo hình ảnh, chép lời âm thanh |
| **Web** | Tìm kiếm, tải trang và tự động hóa trình duyệt |
| **Dịch vụ** | Nền tảng đám mây, nhắn tin và mọi máy chủ MCP |
| **Thiết bị** | SwitchBot, Matter, ECHONET Lite, BACnet, Modbus TCP, OPC UA |
| **Giọng nói** | Trò chuyện thời gian thực (tùy chọn) |

### Mô hình và nhà cung cấp
<!-- README-SYNC:providers -->

Đặt `UAGENT_PROVIDER` để đổi nhà cung cấp; công cụ của bạn vẫn giữ nguyên.

- **Đám mây:** OpenAI, Claude, Gemini, Vertex AI, Azure OpenAI, Amazon Bedrock, Grok, DeepSeek, Qwen, OpenRouter, và nhiều nhà cung cấp khác
- **Cục bộ:** Ollama, llama.cpp, LM Studio, Microsoft Foundry Local, vLLM

Xem [mọi thiết lập nhà cung cấp](ENVIRONMENT.md).

### Công cụ, skill và plugin
<!-- README-SYNC:extensions -->

Tác nhân tìm công cụ bằng `tool_catalog` và nạp bằng `tool_load`, nên danh mục lớn không chiếm hết ngữ cảnh của mô hình. Bạn có thể thêm công cụ mà không cần sửa UAG:

| Cần thêm | Bắt đầu với |
| :--- | :--- |
| Agent Skills từ SkillsMP hoặc ClawHub | `:skills mp_search <từ khóa>` |
| Plugin tương thích với Claude Code | `:plugin install <nguồn>` |
| Máy chủ MCP | [Hướng dẫn MCP và OAuth](MCP_OAUTH_PROXY_GUIDE.md) |
| Công cụ của bạn bằng Python hoặc Rust | [Hướng dẫn tạo công cụ](TOOL_CREATOR_GUIDE.vi.md) |

Plugin và công cụ tự tạo là mã chạy trên máy bạn. Chỉ cài những gì bạn tin tưởng.

### Việc dài và tự động hóa
<!-- README-SYNC:automation -->

- **[Auto-pilot](README_AUTO.md):** `:auto <mục tiêu>` tiếp tục làm việc qua nhiều vòng cho đến khi đạt mục tiêu. **F12** sẽ dừng lại.
- **[Tác nhân phụ](MULTI_AGENT_RUNTIME.md):** chia việc giữa các tác nhân, chạy song song khi có thể.
- **[Tác vụ theo lịch](SET_TIMER.md):** chạy yêu cầu vào lúc khác, kể cả khi UAG không chạy.

### Phiên và bộ nhớ
<!-- README-SYNC:context-memory -->

- **Phiên làm việc** được lưu trong SQLite, nên bạn có thể tìm và tiếp tục việc cũ.
- **[Bộ nhớ](MEMORY.md)** giữ những điều bạn muốn UAG nhớ giữa các phiên.
- **[Kết quả dài](CONTEXT_COMPRESSION.vi.md)** được lưu thành tệp. Tác nhân chỉ đọc phần cần thiết bằng `artifact_read`.

### Ngôn ngữ
<!-- README-SYNC:languages -->

UAG có 38 ngôn ngữ. Bản dịch gồm cả giao diện lẫn những gì mô hình đọc: lời nhắc hệ thống, mô tả công cụ và từ khóa tìm công cụ.

## Tài liệu
<!-- README-SYNC:documentation -->

| Thiết lập và sử dụng | Mở rộng và phát triển |
| :--- | :--- |
| [Bắt đầu nhanh trên Windows](QUICKSTART.md) | [Hướng dẫn tạo công cụ](TOOL_CREATOR_GUIDE.vi.md) |
| [Tùy chọn khởi động và lệnh](USAGE.vi.md) | [Phát triển plugin](../src/uagent/docs/DEVELOP_PLUGIN.md) (tiếng Nhật) |
| [Cài đặt và nhà cung cấp](ENVIRONMENT.md) | [Kiến trúc](ARCHITECTURE.md) |
| [Công cụ nhắn tin](COMMUNICATION.md) | [Hướng dẫn cho nhà phát triển](../src/uagent/docs/DEVELOP.md) |
| [Thiết bị IoT](IOT_USECASE.md) | [Khả năng quan sát](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |

[Mục lục tài liệu](INDEX.md) liệt kê tất cả. README này cũng có bằng [ngôn ngữ khác](README.translations.md).

## Đóng góp
<!-- README-SYNC:contributing -->

Chúng tôi hoan nghênh báo lỗi, sửa tài liệu, bản dịch, công cụ và các pull request có phạm vi rõ ràng. Để chuẩn bị bản phát triển:

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

Trước khi gửi pull request thay đổi mã Python, hãy chạy các bước kiểm tra và kiểm thử liên quan:

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

Xem chi tiết trong [AGENTS.md](../AGENTS.md) và [hướng dẫn cho nhà phát triển](../src/uagent/docs/DEVELOP.md).

## Giấy phép
<!-- README-SYNC:license -->

UAG được phát hành theo [Apache License 2.0](../LICENSE). Giấy phép của các gói phụ thuộc và dữ liệu đi kèm được liệt kê trong [LICENSE-THIRD-PARTY.md](../LICENSE-THIRD-PARTY.md).

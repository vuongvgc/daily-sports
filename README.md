# fb_football — Hệ thống tự động quét tin & đăng Fanpage bóng đá (70/30)

Thư mục độc lập dùng cho Fanpage bóng đá (không ảnh hưởng tới dự án `cron-cast` ở thư mục gốc).

## Luồng hoạt động
1. **Quét RSS bóng đá nước ngoài** (`config/sources.yaml`: BBC Sport, Sky Sports, The Guardian, ESPN FC) và chống trùng bài qua `state/posted.json`.
2. **Biên tập giọng văn 70/30** bằng Gemini (`src/writer.py`):
   - **70% Góc nhìn sắc sảo** (bóc tách 1 chi tiết đắt giá, thẳng thắn, có chính kiến).
   - **30% Tin nóng ngắn + châm biếm tinh tế** (không dùng văn mẫu troll cũ).
3. **Tự tạo ảnh card 1080x1080** (`src/card_generator.py`) mang tên Page, hoàn toàn an toàn bản quyền.
4. **Đăng lên Facebook Page** (`src/facebook_client.py`):
   - Giai đoạn 1 (`ENABLE_AFFILIATE=false`): Đăng 100% bài sạch không link để kéo follow & reach.
   - Giai đoạn 2 (`ENABLE_AFFILIATE=true`): Tự động bình luận link Shopee Affiliate dưới bài (hỗ trợ cả `config/products.json` lẫn Shopee Affiliate Open API GraphQL).

## Lệnh chạy nhanh

```bash
cp fb_football/.env.example fb_football/.env
# Điền PAGE_NAME, FB_PAGE_ID, FB_PAGE_ACCESS_TOKEN vào fb_football/.env

# 1. Kiểm tra kết nối Fanpage
.venv/bin/python -m fb_football.src.main check-fb

# 2. Chạy thử (xuất bài + ảnh ra fb_football/output/, chưa đăng lên Facebook)
.venv/bin/python -m fb_football.src.main run --dry-run

# 3. Đăng thật lên Facebook Page
.venv/bin/python -m fb_football.src.main run --live
```

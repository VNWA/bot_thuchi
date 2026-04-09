# User Manager Flow

## Muc tieu
- Lenh vao chuc nang user: `/lenh_user`
- Chi `admin`, `super_admin`, `SUPER_ADMIN` trong `.env` duoc su dung
- Toan bo thao tac chinh dung nut chon + hoi dap

## Role dinh nghia
- `SUPER_ADMIN (.env)`: cao nhat, khong duoc xoa
- `super_admin` (bang `super_admins`): super admin thuong
- `admin` (bang `admins`)
- `user` (bang `users`)

## Menu `/lenh_user`
- Admin nhin thay:
  - Them user
  - Xoa user
  - Danh sach user
- Super admin (thuong + env) nhin them:
  - Danh sach admin
  - Danh sach super admin

## Them user (button -> hoi dap)
1. Bam `Them user`
2. Bot hoi: `username la gi?`
3. Nguoi dung nhap `@username`
4. Bot hoi role:
   - Neu actor la `admin` hoac `super_admin thuong`: role `user`, `admin`
   - Neu actor la `SUPER_ADMIN .env`: role `user`, `admin`, `super_admin`
5. Bot tao user:
   - Luu vao `users`
   - Ghi nguoi tao vao `user_creators`
   - Neu role `admin`/`super_admin` thi them vao `admins`
   - Neu role `super_admin` thi them vao `super_admins`

## Xoa user (button -> hoi dap)
1. Bam `Xoa user`
2. Bot hoi: `username can xoa?`
3. Nhap `@username`
4. Rule xoa:
   - Khong duoc xoa `SUPER_ADMIN` trong `.env`
   - `admin` chi xoa duoc user do chinh minh tao (`user_creators.created_by`)
   - Khong xoa duoc user neu da co `sessions` hoac `transactions`
   - Chi `SUPER_ADMIN .env` moi xoa duoc `super_admin`
5. Khi xoa:
   - Xoa o `super_admins`, `admins`, `user_creators`, `users`

## Danh sach
- Danh sach user: tat ca username trong `users`
- Danh sach admin: tat ca username trong `admins`
- Danh sach super admin:
  - Luon hien `SUPER_ADMIN` trong `.env`
  - Cong them `super_admins` trong DB (khong lap)

## Ky thuat router
- `/lenh_user` mo menu
- Callback button:
  - `um:add`, `um:delete`, `um:list_users`, `um:list_admins`, `um:list_supers`, `um:close`
  - `um:role:user|admin|super_admin`
- Input text tiep theo duoc xu ly boi state `context.user_data["user_mgmt_flow"]`


# 刷机必读：机型匹配与 failsafe 恢复

## 为什么必须核对机型

本仓库一次编译产出多个机型镜像，文件名里带机型名。**刷错机型不会报错，但会在每次启动时掉进 failsafe**：

- 管理地址（默认 `192.168.1.1`）能 ping 通，ARP 正常；
- LuCI(80) / SSH(22) / telnet(23) / DNS(53) 全部拒接（TCP 直接 RST）；
- 没有 DHCP 租约，只能靠静态 IP 摸；
- 看起来像“网线插错”或“固件坏了”，实际是**内核起来了、用户态没起来**。

根因：机型 DTS 里声明的按键（`gpio-keys`）在别的板子上是空焊悬空的，按 `GPIO_ACTIVE_LOW` 会被读成“按下”，preinit 判定 `failsafe button ... was pressed`，于是每次启动都进 failsafe。上游 `target/linux/*/dts/rtl9617c-pt1570-h10-ct.dts` 的注释里对这一点有明确说明。

## 机型对照

| 机身贴纸 | profile | 镜像文件名关键字 |
| --- | --- | --- |
| PT1500-H01 2.5G | `youhua_pt1500_h01_2p5g` | `youhua_pt1500_h01_2p5g` |
| PT1500-H10 2.5G | `youhua_pt1500_h10_2p5g` | `youhua_pt1500_h10_2p5g` |
| PT1570-H10-CT 2.5G | `youhua_pt1570_h10_ct_2p5g` | `youhua_pt1570_h10_ct_2p5g` |
| PT1570-H10-CU 2.5G | `youhua_pt1570_h10_cu_2p5g` | `youhua_pt1570_h10_cu_2p5g` |
| PT1570-R10 4GE | `youhua_pt1570_r10_4ge` | `youhua_pt1570_r10_4ge` |

CT / CU 只差两个按键的 GPIO 定义，刷反了就是上面那个现象。

## 刷之前必做

    cat /tmp/sysinfo/board_name      # 例如 youhua,pt1500-h01-2p5g
    sysupgrade -T <image.itb>        # 校验 SUPPORTED_DEVICES，不匹配会直接拒绝

机型不符就换包，**不要加 `-F` 强刷**。

## 已经进了 failsafe 怎么救

网络层进不去（没有 telnet、没有 SSH），只能走 U-Boot：

1. 电脑网卡静态 `192.168.1.10/24`，起 TFTP 服务，把对应机型的 `*-initramfs-recovery.itb` 放进去；
2. 串口进 U-Boot：

       setenv ipaddr 192.168.1.1
       setenv serverip 192.168.1.10
       tftpboot 0x80000000 <机型>-initramfs-recovery.itb
       bootm

3. 进 recovery 之后再刷正式镜像：

       sysupgrade -n /tmp/<机型>-squashfs-sysupgrade.itb

`sysupgrade -n` 表示不保留配置；如果确认配置没问题，也可以去掉 `-n`。

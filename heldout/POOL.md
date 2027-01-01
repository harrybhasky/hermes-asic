# Held-out protocol trial: the pool

This file is fixed from the commit that adds it. It must not change afterwards. `heldout/draw.py` checks its
SHA-256 against the value in `heldout/COMMITMENT.md` before drawing.

None of these protocols has a native Kairos program in `examples/` or a translated PIO program in
`examples/pio/` at the time of this commit, so none can be copied. Each one is defined by a public specification and can be checked by an independent decoder.

| # | id | Protocol | Role Kairos plays | Public spec |
|---|---|---|---|---|
| 1 | i2s_tx | I2S stereo audio, 16-bit, Philips format | controller TX (BCLK, WS, SD) | NXP/Philips I2S bus specification (1986, rev. 2022 UM11732) |
| 2 | microwire_read | Microwire 93C46 EEPROM READ (x16) | controller | Microchip 93C46 data sheet |
| 3 | smbus_pec | SMBus block write with PEC (CRC-8) | controller | SMBus specification 3.x |
| 4 | lin_frame | LIN 2.x frame: break, sync, protected ID, data, enhanced checksum | commander | LIN specification 2.2A / ISO 17987 |
| 5 | sent_tx | SAE J2716 SENT fast channel frame (sync, status, 6 data nibbles, CRC-4) | transmitter | SAE J2716 (public summaries; CRC per spec) |
| 6 | wiegand26 | Wiegand 26-bit card frame | reader-side transmitter (D0/D1) | SIA AC-01 Wiegand |
| 7 | dali_fwd | DALI forward frame (16-bit, biphase, 1200 bit/s) | control device | IEC 62386-101/102 |
| 8 | hdlc_frame | HDLC frame: flags, zero-bit insertion, FCS-16 (CRC-CCITT) | transmitter | ISO/IEC 13239 |
| 9 | sirc_tx | Sony SIRC 12-bit IR command (40 kHz carrier) | transmitter | Sony SIRC (public descriptions) |
| 10 | rc5_tx | Philips RC-5 IR command (Manchester, 36 kHz carrier) | transmitter | Philips RC-5 (public descriptions) |
| 11 | tm1637 | TM1637 LED driver: command + data write | controller | Titan Micro TM1637 data sheet |
| 12 | hd44780_4bit | HD44780 LCD 4-bit parallel write (init + text) | controller | Hitachi HD44780U data sheet |
| 13 | dht22_sensor | DHT22/AM2302 one-wire sensor reply | sensor (target) | Aosong AM2302 data sheet |
| 14 | modbus_rtu | Modbus RTU request frame (UART 8E1 + CRC-16, 3.5-char gaps) | client | Modbus over serial line V1.02 |
| 15 | ppm_tx | RC PPM sum signal: 8 channels, fixed separators, sync gap, widths from FIFO | transmitter | (standard RC PPM timing) |
| 16 | quad_gen | Quadrature encoder A/B output, direction + step count from FIFO | generator | (standard quadrature) |
| 17 | onewire_target | 1-Wire target: reset/presence + READ ROM reply | target | Maxim AN126 / DS18B20 data sheet |
| 18 | spdif_subframe | S/PDIF (IEC 60958) subframes: preambles, biphase-mark, parity | transmitter | IEC 60958-1/-3 |
| 19 | spi3wire | 3-wire SPI (shared SDIO, mode 3): write register, then read | controller | e.g. ADXL345 data sheet 3-wire mode |
| 20 | mdio_c22 | MDIO clause 22 read and write | station management | IEEE 802.3 clause 22 |
| 21 | sdi12 | SDI-12 break + address query (1200 baud 7E1, inverted) | data recorder | SDI-12 specification v1.4 |
| 22 | sbus_tx | Futaba S.BUS frame: 25 bytes, 100 kbaud 8E2 inverted, 16 x 11-bit channels | transmitter | (public S.BUS descriptions) |
| 23 | rc6_tx | Philips RC-6 mode 0 IR command | transmitter | Philips RC-6 (public descriptions) |
| 24 | unio | Microchip UNI/O bus: standby pulse, start header, READ | controller | Microchip 11LC010 data sheet |
| 25 | iso7816_t0 | ISO 7816-3 character (even parity, guard time, error signal) | card side | ISO/IEC 7816-3 |
| 26 | pdm_out | PDM 1-bit audio stream from FIFO samples (first-order sigma-delta) | modulator | (standard first-order delta-sigma) |
| 27 | dcc_tx | NMRA DCC baseline packet: preamble, 58/100 µs bits, XOR error byte | command station | NMRA S-9.1 and S-9.2 |
| 28 | ps2_host | PS/2 host-to-device command (inhibit, request-to-send, ACK) | host | IBM PS/2 Technical Reference |
| 29 | bmc_pd | USB Power Delivery BMC: preamble, SOP, 4b5b header, CRC-32, EOP | source | USB PD specification r3.x (BMC PHY) |
| 30 | i2c_10bit | I2C controller write with 10-bit addressing | controller | NXP UM10204 |

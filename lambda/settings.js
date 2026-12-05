// A fresh checkout uses example data for local tests. The private deployment
// archive always includes the operator's config.json.
const { existsSync } = require("fs");
const { join } = require("path");
module.exports = existsSync(join(__dirname, "config.json"))
  ? require("./config.json") : require("./config.example.json");
